//! stoner-hook <agent> — `stoner hook <agent>`(src/stoner/hook.py) 의 빠른 경로.
//!
//! 이미 기록된 세션의 이벤트(도구 호출마다 오는 가장 잦은 경우)와 대기 메시지 주입은 여기서 처리함.
//! 아래는 아무것도 쓰기 전에 Python 으로 넘김 (읽은 stdin 을 그대로 다시 먹임):
//! 첫 기록(에이전트 pid·버전을 ps 로 찾음) · 종료된 세션 되살림 · DB 없음 · 스키마 버전 다름 · 예상 밖 입력 · panic ·
//! 사용자 응답 대기 기록(session_wait)이 있는 세션의 프롬프트·도구 실행·Stop (옮긴 탭 되돌림, waittab.py).
//! PreToolUse 는 도구 제한 표시가 붙은 세션·'같은 종류 허용'이 살아 있는 세션·stoner 글자가 적힌 도구 호출만
//! Python(guard.py)으로 넘기고 나머지는 아무것도 하지 않음.
//! 어떤 경우에도 exit 0, stdout 은 대기 메시지 주입 JSON·도구 제한 결정 JSON 뿐 (hook.py 와 같은 약속, tests/test_hook_contract.py).
use regex::Regex;
use rusqlite::{params, ErrorCode, OptionalExtension, TransactionBehavior};
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;
use std::io::{Read, Write};
use std::process::{exit, Stdio};
use std::sync::OnceLock;
use stoner_native::py::{self, PPath};
use stoner_native::{db, mailbox, python, text, Delegate};

const AGENTS: [&str; 3] = ["claude", "codex", "gemini"];
const PATH_KEYS: [&str; 7] = [
    "cwd",
    "workdir",
    "path",
    "file_path",
    "notebook_path",
    "new_cwd",
    "old_cwd",
];
const WRITE_TOOLS: [&str; 4] = ["Edit", "Write", "MultiEdit", "NotebookEdit"];
/// hook.SCRATCH_DIRS
const SCRATCH_DIRS: [&str; 4] = [
    "/tmp/",
    "/private/tmp/",
    "/var/folders/",
    "/private/var/folders/",
];
const ABS_PREFIXES: [&str; 5] = ["~/", "/Users/", "/private/", "/tmp/", "/Volumes/"];
const RETRY_PID_EVENTS: [&str; 2] = ["SessionStart", "UserPromptSubmit"];
// waittab.CLEAR_EVENTS: 사용자 응답을 기다리던 세션(session_wait)이면 옮긴 탭 되돌리기는 Python 이 함
const WAIT_CLEAR_EVENTS: [&str; 5] = [
    "UserPromptSubmit",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
    "SessionEnd",
];

// hook.py TURN_END_EVENTS: 턴이 끝난 이벤트 → agent_session.turn_ended_at (lanes.py)
const TURN_END_EVENTS: [&str; 2] = ["Stop", "SessionEnd"];
// Claude SessionStart sources that begin a new turn context. compact keeps the idle turn and its rewake waiter.
// src/stoner/hook.py CLAUDE_RESET_SOURCES 와 같음
const CLAUDE_RESET_SOURCES: [&str; 3] = ["startup", "resume", "clear"];

// Claude Stop 은 주입하지 않음 (hook.py INJECT_EVENTS 참고): async 라 출력이 대화에 안 들어가는데 '전달됨' 으로
// 표시하면 깨우기 대기자가 그 메시지로 세션을 깨우지 않음
fn inject_events(agent: &str) -> &'static [&'static str] {
    match agent {
        "claude" => &["SessionStart", "UserPromptSubmit", "PostToolUse"],
        "codex" => &["SessionStart", "UserPromptSubmit", "PostToolUse"],
        _ => &[],
    }
}

enum Fail {
    Delegate,
    /// DB 잠김: Python 에 넘기면 다시 3초를 기다려 hook timeout 을 넘길 수 있어서 기록만 남김
    Log(String),
}

impl From<Delegate> for Fail {
    fn from(_: Delegate) -> Fail {
        Fail::Delegate
    }
}

impl From<rusqlite::Error> for Fail {
    fn from(e: rusqlite::Error) -> Fail {
        if let rusqlite::Error::SqliteFailure(f, _) = &e {
            if matches!(f.code, ErrorCode::DatabaseBusy | ErrorCode::DatabaseLocked) {
                return Fail::Log(format!("sqlite busy: {e}"));
            }
        }
        Fail::Delegate
    }
}

type R<T> = Result<T, Fail>;

/// hook.py 의 정규식. 컴파일이 hook 한 번 실행 시간의 상당 부분이라 필요한 글자가 있을 때만 컴파일함.
/// Python 의 \s·\S 는 \x1c-\x1f 도 공백으로 봐서 그 범위를 더함
fn lazy(cell: &'static OnceLock<Regex>, pattern: &str) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern).expect("hook regex"))
}

/// PATCH_FILE_RE 는 "*** " 가 있는 문자열에만 맞을 수 있음
fn patch_files(s: &str) -> Vec<&str> {
    static RE: OnceLock<Regex> = OnceLock::new();
    if !s.contains("*** ") {
        return vec![];
    }
    lazy(&RE, r"(?m)^\*\*\* (?:Add|Update|Delete) File: (.+)$")
        .captures_iter(s)
        .map(|c| c.get(1).map_or("", |m| m.as_str()))
        .collect()
}

fn pr_url_full() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    lazy(&RE, r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$")
}

/// GH_PR_CREATE_RE 는 "gh" 가 있는 명령에만 맞을 수 있음
fn gh_pr_create(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    command.contains("gh")
        && lazy(&RE, r"(?:^|[\n;&|(])[\s\x1C-\x1F]*(?:\w+=[^\s\x1C-\x1F]*[\s\x1C-\x1F]+)*gh[\s\x1C-\x1F]+pr[\s\x1C-\x1F]+create\b")
            .is_match(command)
}

/// hook.worktree_root: 가장 가까운 .git 이 있는 상위 폴더 (홈에서 멈춤)
fn worktree_root(path: &PPath, home: &PPath) -> Option<PPath> {
    let mut p = path.clone();
    while !p.exists() && !p.is_top() {
        p = p.parent();
    }
    if p.is_file() {
        p = p.parent();
    }
    while !p.is_top() && &p != home {
        if p.child(".git").exists() {
            return Some(p);
        }
        p = p.parent();
    }
    None
}

/// hook.ABS_PATH_RE 는 lookbehind 가 있어 regex crate 로 못 써서 같은 규칙을 손으로 구현:
/// 앞 글자가 문자열 처음·공백·`='"(` 이고 `~/ /Users/ /private/ /tmp/ /Volumes/` 로 시작하면 공백·`'"`;|&<>()` 전까지
fn abs_path_matches(s: &str) -> Vec<&str> {
    let stop = |c: char| py::isspace(c) || "'\"`;|&<>()".contains(c);
    let mut out = Vec::new();
    let mut i = 0;
    while i < s.len() {
        if !s.is_char_boundary(i) {
            i += 1;
            continue;
        }
        let boundary = s[..i]
            .chars()
            .next_back()
            .is_none_or(|c| py::isspace(c) || "='\"(".contains(c));
        if boundary {
            if let Some(pre) = ABS_PREFIXES.iter().find(|p| s[i..].starts_with(**p)) {
                let tail = &s[i + pre.len()..];
                let end = i + pre.len() + tail.find(stop).unwrap_or(tail.len());
                out.push(&s[i..end]);
                i = end;
                continue;
            }
        }
        i += 1;
    }
    out
}

fn payload_cwd(payload: &Map<String, Value>) -> R<PPath> {
    match payload.get("cwd") {
        Some(Value::String(s)) if !s.is_empty() => Ok(PPath::parse(s)),
        Some(v) if py::truthy(v) => Err(Fail::Delegate),
        _ => Ok(PPath::parse(
            &std::env::current_dir()
                .map_err(|_| Fail::Delegate)?
                .to_string_lossy(),
        )),
    }
}

fn absolute(p: PPath, cwd: &PPath) -> PPath {
    if p.abs {
        p
    } else {
        cwd.join(&p)
    }
}

/// hook.candidate_paths
fn candidate_paths(payload: &Map<String, Value>, cwd: &PPath) -> R<Vec<PPath>> {
    fn walk(v: &Value, key: Option<&str>, found: &mut Vec<PPath>, cwd: &PPath) {
        let mut add = |raw: &str| found.push(absolute(PPath::parse(&py::expanduser(raw)), cwd));
        match v {
            Value::Object(m) => m.iter().for_each(|(k, v)| walk(v, Some(k), found, cwd)),
            Value::Array(a) => a.iter().for_each(|v| walk(v, key, found, cwd)),
            Value::String(s) => {
                if key.is_some_and(|k| PATH_KEYS.contains(&k)) && !s.is_empty() {
                    add(s);
                }
                for m in abs_path_matches(s) {
                    add(m);
                }
                for m in patch_files(s) {
                    add(py::strip(m));
                }
            }
            _ => {}
        }
    }
    let mut found = vec![cwd.clone()];
    if let Some(ti) = payload.get("tool_input") {
        walk(ti, None, &mut found, cwd);
    }
    for key in ["new_cwd", "old_cwd"] {
        match payload.get(key) {
            Some(Value::String(s)) if !s.is_empty() => {
                found.push(absolute(PPath::parse(&py::expanduser(s)), cwd))
            }
            Some(v) if py::truthy(v) => return Err(Fail::Delegate),
            _ => {}
        }
    }
    Ok(found)
}

/// hook.work_paths
fn work_paths(payload: &Map<String, Value>, cwd: &PPath) -> Vec<PPath> {
    let mut found = vec![cwd.clone()];
    if let Some(Value::String(s)) = payload.get("new_cwd") {
        if !s.is_empty() {
            found.push(PPath::parse(&py::expanduser(s)));
        }
    }
    let mut found: Vec<PPath> = found.into_iter().map(|p| absolute(p, cwd)).collect();
    found.extend(edited_files(payload, cwd));
    found
}

/// hook.edited_files
fn edited_files(payload: &Map<String, Value>, cwd: &PPath) -> Vec<PPath> {
    let mut found = vec![];
    let tool_input = payload.get("tool_input");
    if let (Some(Value::Object(ti)), Some(Value::String(tool))) =
        (tool_input, payload.get("tool_name"))
    {
        if WRITE_TOOLS.contains(&tool.as_str()) {
            for k in ["file_path", "notebook_path"] {
                if let Some(Value::String(s)) = ti.get(k) {
                    if !s.is_empty() {
                        found.push(PPath::parse(&py::expanduser(s)));
                    }
                }
            }
        }
    }
    let mut stack: Vec<&Value> = tool_input.into_iter().collect();
    while let Some(v) = stack.pop() {
        match v {
            Value::Object(m) => stack.extend(m.values()),
            Value::Array(a) => stack.extend(a.iter()),
            Value::String(s) => found.extend(
                patch_files(s)
                    .into_iter()
                    .map(|m| PPath::parse(&py::expanduser(py::strip(m)))),
            ),
            _ => {}
        }
    }
    found.into_iter().map(|p| absolute(p, cwd)).collect()
}

/// GIT_WORK_RE 는 "git" 이 있는 명령에만 맞을 수 있음
fn git_work(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    command.contains("git")
        && lazy(&RE, r"(?:^|[\n;&|(])[\s\x1C-\x1F]*(?:\w+=[^\s\x1C-\x1F]*[\s\x1C-\x1F]+)*git[\s\x1C-\x1F]+(?:-[cC][\s\x1C-\x1F]+[^\s\x1C-\x1F]+[\s\x1C-\x1F]+)*(?:commit|push|worktree[\s\x1C-\x1F]+add|checkout[\s\x1C-\x1F]+-[bB]|switch[\s\x1C-\x1F]+-[cC])(?:[\s\x1C-\x1F]|$)")
            .is_match(command)
}

/// hook.did_work: 파일 수정·커밋 등 실제 작업 → agent_session.work_at
fn did_work(payload: &Map<String, Value>, event: &str, cwd: &PPath) -> bool {
    if event != "PostToolUse" {
        return false;
    }
    let memory = format!("{}/.claude/projects/", PPath::parse(&py::home()).to_s());
    if edited_files(payload, cwd).iter().any(|p| {
        let p = p.to_s();
        !p.starts_with(&memory) && !SCRATCH_DIRS.iter().any(|d| p.starts_with(d))
    }) {
        return true;
    }
    let Some(Value::Object(ti)) = payload.get("tool_input") else {
        return false;
    };
    let command = ["command", "cmd"]
        .iter()
        .find_map(|k| ti.get(*k).filter(|v| py::truthy(v)));
    match command {
        Some(Value::String(s)) => git_work(s),
        Some(Value::Array(items)) => {
            let parts: Vec<&str> = items.iter().filter_map(Value::as_str).collect();
            git_work(&parts.join("\n"))
        }
        _ => false,
    }
}

/// hook.created_prs. Python 이 문자열이 아닌 값을 str()·join 으로 다루는 경우는 넘김
fn created_prs(payload: &Map<String, Value>, event: &str) -> R<Vec<String>> {
    if event != "PostToolUse" {
        return Ok(vec![]);
    }
    let command = match payload.get("tool_input") {
        Some(Value::Object(ti)) => match ti
            .get("command")
            .filter(|v| py::truthy(v))
            .or_else(|| ti.get("cmd").filter(|v| py::truthy(v)))
        {
            None => String::new(),
            Some(Value::String(s)) => s.clone(),
            Some(Value::Array(items)) => items
                .iter()
                .map(|v| v.as_str().map(String::from))
                .collect::<Option<Vec<_>>>()
                .ok_or(Fail::Delegate)?
                .join("\n"),
            Some(_) => return Err(Fail::Delegate),
        },
        _ => String::new(),
    };
    let empty = Value::String(String::new());
    let response = payload
        .get("tool_response")
        .filter(|v| py::truthy(v))
        .unwrap_or(&empty);
    let tool_name = match payload.get("tool_name") {
        Some(Value::String(s)) => s.as_str(),
        Some(v) if py::truthy(v) => return Err(Fail::Delegate),
        _ => "",
    };
    if tool_name.ends_with("create_pull_request") {
        // Keep MCP result decoding in the Python hook for this uncommon tool call.
        return Err(Fail::Delegate);
    }
    if !gh_pr_create(&command) {
        return Ok(vec![]);
    }
    let text = match response {
        Value::Object(m) => match m.get("stdout") {
            Some(Value::String(s)) => s.as_str(),
            Some(v) if py::truthy(v) => return Err(Fail::Delegate),
            _ => "",
        },
        Value::String(s) => s.as_str(),
        _ => return Err(Fail::Delegate),
    };
    let last = py::splitlines(text)
        .into_iter()
        .rev()
        .map(py::strip)
        .find(|l| pr_url_full().is_match(l));
    Ok(last.map(|l| vec![l.to_string()]).unwrap_or_default())
}

/// agents.env_stack 을 ">" 로 이은 것 (바깥 → 안쪽). cmux 안에서도 GHOSTTY_* 가 잡혀서 cmux 를 먼저 판정
fn env_stack() -> String {
    let mut stack: Vec<String> = vec![];
    if db::env_nonempty("CMUX_WORKSPACE_ID").is_some() {
        stack.push("cmux".into());
    } else if db::env_nonempty("GHOSTTY_SURFACE_ID").is_some()
        || std::env::var("TERM_PROGRAM").is_ok_and(|v| v == "ghostty")
    {
        stack.push("ghostty".into());
    }
    if std::env::var("HERDR_ENV").is_ok_and(|v| v == "1") {
        stack.push("herdr".into());
    }
    if stack.is_empty() {
        if let Some(term) = db::env_nonempty("TERM_PROGRAM") {
            stack.push(term.to_lowercase());
        }
    }
    stack.join(">")
}

/// hook.handle 중 기록·주입 부분. 첫 기록·되살림이면 쓰기 전에 Delegate
fn handle(agent: &str, payload: &Map<String, Value>, now: f64) -> R<Option<String>> {
    let session_id = match payload.get("session_id") {
        Some(Value::String(s)) if !s.is_empty() => s.as_str(),
        Some(v) if py::truthy(v) => return Err(Fail::Delegate),
        _ => return Ok(None),
    };
    let event = match payload.get("hook_event_name") {
        None => "",
        Some(Value::String(s)) => s.as_str(),
        Some(_) => return Err(Fail::Delegate),
    };
    if agent == "claude" && event == "SessionStart" {
        return Err(Fail::Delegate); // Python records the agent PID and start time together.
    }
    if agent == "codex"
        && event == "SessionStart"
        && (db::env_nonempty("STONER_LAUNCH_ID").is_some() || db::env_nonempty("STONER_DISPATCH_RESUME").is_some())
    {
        return Err(Fail::Delegate); // Python binds a reserved launch or checks a managed resume before delivery.
    }
    let codex_stop = agent == "codex" && event == "Stop";
    let home = PPath::parse(&py::home());
    let cwd = payload_cwd(payload)?;
    let roots: BTreeSet<PPath> = candidate_paths(payload, &cwd)?
        .iter()
        .filter_map(|p| worktree_root(p, &home))
        .collect();
    let worked: BTreeSet<PPath> = work_paths(payload, &cwd)
        .iter()
        .filter_map(|p| worktree_root(p, &home))
        .filter(|p| roots.contains(p))
        .collect();
    let prs = created_prs(payload, event)?;

    let mut conn = db::open()?;
    if event == "SessionStart" && mailbox::needs_policy(&conn, session_id)? {
        return Err(Fail::Delegate);
    }
    let state: Option<(Option<f64>, Option<i64>, Option<String>, bool)> = conn
        .query_row(
            "SELECT ended_at, pid, continued_in, agent = 'claude' AND pid_start_id IS NULL \
             FROM agent_session WHERE session_id = ?",
            [session_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
        )
        .optional()?;
    let Some((ended, pid, continued, legacy_claude)) = state else {
        return Err(Fail::Delegate);
    };
    // Dispatcher prompts already delegate below. For Stop, only a legacy Claude
    // registration can need the Python process-identity check.
    if agent == "claude"
        && event == "Stop"
        && legacy_claude
        && ended.is_none()
        && continued.is_none()
        && pid.is_some_and(|p| p > 1)
        && mailbox::is_dispatcher(&conn, session_id)?
    {
        return Err(Fail::Delegate);
    }
    // The first prompt of a session Stoner launched for a handoff: Python checks the managed launch prompt before
    // recording that handoff as the turn origin (hook.py). Every other Claude prompt clears the origin here.
    if agent == "claude"
        && event == "UserPromptSubmit"
        && conn
            .query_row(
                "SELECT 1 FROM spawned_work w JOIN agent_session s USING (session_id) \
                 WHERE w.session_id = ? AND w.handoff_id IS NOT NULL \
                 AND s.last_prompt_at IS NULL AND s.turn_ended_at IS NULL",
                [session_id],
                |_| Ok(()),
            )
            .optional()?
            .is_some()
    {
        return Err(Fail::Delegate);
    }
    let continued = continued.is_some_and(|c| !c.is_empty());
    if WAIT_CLEAR_EVENTS.contains(&event)
        && conn
            .query_row(
                // waittab.PENDING_SQL: 기다리는 중이거나 탭 되돌리기를 다시 시도할 기록
                "SELECT 1 FROM session_wait WHERE session_id = ? \
                 AND (cleared_at IS NULL OR restore_failures BETWEEN 1 AND 2)",
                [session_id],
                |_| Ok(()),
            )
            .optional()?
            .is_some()
    {
        return Err(Fail::Delegate);
    }
    // dispatcher 터미널 입력 기록·원문 ID 안내는 Python 이 함 (guard.record_prompt)
    if event == "UserPromptSubmit" && mailbox::is_dispatcher(&conn, session_id)? {
        return Err(Fail::Delegate);
    }
    // 합친 옛 ID 로 프롬프트가 오면 다시 열어 쓰는 것 → 연결 끊기는 Python 이 함 (hook.py reopen_continued)
    if continued && event == "UserPromptSubmit" {
        return Err(Fail::Delegate);
    }
    // relay 표시가 붙은 세션의 프롬프트 → 사용자 입력 턴이면 표시를 푸는 판정은 Python 이 함 (guard.on_prompt)
    if event == "UserPromptSubmit"
        && conn
            .query_row(
                "SELECT 1 FROM session_guard WHERE peer = 'relay' AND session_id IN \
                 (?1, (SELECT continued_in FROM agent_session WHERE session_id = ?1)) LIMIT 1",
                [session_id],
                |_| Ok(()),
            )
            .optional()?
            .is_some()
    {
        return Err(Fail::Delegate);
    }
    if event != "SessionEnd"
        && !continued
        && (ended.is_some()
            || (pid.is_some_and(|p| p != 0) && !db::alive(pid))
            || (pid.is_none() && RETRY_PID_EVENTS.contains(&event)))
    {
        return Err(Fail::Delegate);
    }

    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let in_herdr = std::env::var("HERDR_ENV").is_ok_and(|v| v == "1");
    let cmux_surface = if in_herdr {
        None
    } else {
        db::env_nonempty("CMUX_SURFACE_ID")
    };
    if event == "SessionStart" || (in_herdr && event != "SessionEnd" && !continued) {
        tx.execute(
            "UPDATE agent_session SET env_stack = ?1, cmux_surface = ?2 WHERE session_id = ?3 \
             AND (env_stack IS NOT ?1 OR cmux_surface IS NOT ?2)",
            params![env_stack(), cmux_surface, session_id],
        )?;
    }
    tx.execute(
        "UPDATE agent_session SET last_seen_at = ?, \
         last_prompt_at = CASE WHEN ? THEN ? ELSE last_prompt_at END, \
         ended_at = CASE WHEN ? THEN ? ELSE ended_at END, \
         turn_ended_at = CASE WHEN ? THEN ? ELSE turn_ended_at END, \
         messaging_socket = COALESCE(?, messaging_socket), \
         cmux_surface = COALESCE(?, cmux_surface) WHERE session_id = ?",
        params![
            now,
            event == "UserPromptSubmit",
            now,
            event == "SessionEnd",
            now,
            TURN_END_EVENTS.contains(&event),
            now,
            std::env::var("CLAUDE_CODE_MESSAGING_SOCKET").ok(),
            cmux_surface,
            session_id
        ],
    )?;
    {
        let mut stmt = tx.prepare_cached(
            "INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) \
             VALUES (?, ?, ?, ?, ?) \
             ON CONFLICT(session_id, worktree_path) DO UPDATE SET last_seen_at = excluded.last_seen_at, \
             touches = touches + 1, worked_at = COALESCE(excluded.worked_at, worked_at)",
        )?;
        for p in &roots {
            stmt.execute(params![
                session_id,
                p.to_s(),
                now,
                now,
                worked.contains(p).then_some(now)
            ])?;
        }
    }
    if did_work(payload, event, &cwd) {
        tx.execute(
            "UPDATE agent_session SET work_at = ? WHERE session_id = ? AND work_at IS NULL",
            params![now, session_id],
        )?;
    }
    if event == "PostToolUse" {
        renew_only_assignment(&tx, session_id)?;
    }
    for url in &prs {
        tx.execute(
            "INSERT OR IGNORE INTO session_pr VALUES (?, ?, ?)",
            params![session_id, url, now],
        )?;
    }
    let claude_reset = agent == "claude"
        && event == "SessionStart"
        && matches!(payload.get("source"), Some(Value::String(s)) if CLAUDE_RESET_SOURCES.contains(&s.as_str()));
    if event == "UserPromptSubmit" || event == "SessionEnd" || claude_reset {
        tx.execute(
            "UPDATE agent_session SET waiter_token = NULL, waiter_until = NULL WHERE session_id = ?",
            [session_id],
        )?;
    }
    if agent == "claude"
        && (claude_reset || event == "UserPromptSubmit" || TURN_END_EVENTS.contains(&event))
    {
        tx.execute(
            "UPDATE agent_session SET choice_turn_request = NULL, claude_stop_pending = ? WHERE session_id = ?",
            params![event == "Stop", session_id],
        )?;
    }
    if codex_stop {
        // adapters.codex_wait, hooks_install.WAIT_TIMEOUT
        tx.execute(
            "UPDATE agent_session SET waiter_token='codex-queue',waiter_until=? WHERE session_id=?",
            params![now + 7.0 * 86400.0, session_id],
        )?;
    }
    let mut context: Vec<String> = vec![];
    if agent == "codex" && event == "SessionStart" {
        context.push(text::text(
            "hook.codex_session",
            text::is_en(Some(&tx)),
            &[("session_id", session_id)],
        ));
    }
    if event == "SessionStart" && inject_events(agent).contains(&event) {
        if report_nudge_due(&tx, now)? {
            return Err(Fail::Delegate);
        }
        if let Some(notice) = update_notice(&tx, now)? {
            context.push(notice);
        }
    }
    if inject_events(agent).contains(&event) && mailbox::may_have_mail(&tx, session_id, now)? {
        if let Some(mail) = deliver_mail(&tx, session_id, now)? {
            context.push(mail);
        }
    }
    tx.commit()?;
    if codex_stop && stop_needs_followup(&conn, session_id, payload, now).unwrap_or(true) {
        // The turn boundary is already committed. Retry only post-commit delivery work in Python.
        if let Err(error) = run_stop_followup(payload, now) {
            log_error(agent, &error);
        }
    }

    if context.is_empty() {
        return Ok(None);
    }
    Ok(Some(hook_context(event, &context.join("\n\n"))))
}

fn stop_needs_followup(
    conn: &rusqlite::Connection,
    session: &str,
    payload: &Map<String, Value>,
    now: f64,
) -> Result<bool, Delegate> {
    let may_ask = match payload.get("last_assistant_message") {
        Some(Value::String(message)) => {
            // adapters.forward_question uses tabs.QUESTION_END.
            let last = message.trim_end_matches(|c: char| py::isspace(c) || "*_.)!".contains(c));
            last.ends_with('?') || last.ends_with('？') || last.ends_with("까요")
        }
        Some(other) => py::truthy(other),
        None => false,
    };
    let pending = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM session_wait WHERE session_id=?1
            AND (cleared_at IS NULL OR restore_failures BETWEEN 1 AND 2))
         OR EXISTS(SELECT 1 FROM message WHERE kind='handoff' AND to_type='session' AND to_value=?1
            AND sender NOT LIKE 'external:%' AND (expires_at IS NULL OR expires_at>?2)
            AND (state='accepted' OR (?3 AND state IN ('submitted','working'))))",
        params![session, now, may_ask],
        |row| row.get::<_, bool>(0),
    )?;
    Ok(pending
        || (mailbox::may_have_mail(conn, session, now)?
            && mailbox::pending_for(conn, session, now)?
                .iter()
                .any(mailbox::wake_eligible)))
}

fn run_stop_followup(payload: &Map<String, Value>, now: f64) -> Result<(), String> {
    let Some(mut cmd) = python::command(&[
        "-c",
        "from stoner.hook import codex_stop_after_record; codex_stop_after_record()",
    ]) else {
        return Err("Python unavailable for Codex Stop follow-up".into());
    };
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .spawn()
        .map_err(|e| e.to_string())?;
    let wrote = child
        .stdin
        .take()
        .map(|input| serde_json::to_writer(input, &(payload, now)));
    let outcome = child.wait().map_err(|e| e.to_string())?;
    if matches!(wrote, Some(Ok(()))) && outcome.success() {
        Ok(())
    } else {
        Err(format!("Codex Stop follow-up failed: {outcome}"))
    }
}

/// assignment.lease_sec: 비었거나 숫자가 아니면 기본값, 음수는 0 (failover.setting 과 같은 해석)
fn lease_sec(conn: &rusqlite::Connection) -> rusqlite::Result<f64> {
    const DEFAULT: f64 = 7200.0; // assignment.LEASE_DEFAULT
    Ok(match db::get_setting(conn, "assignment_lease_sec")? {
        Some(raw) if !raw.is_empty() => raw.trim().parse::<f64>().map(|v| v.max(0.0)).unwrap_or(DEFAULT),
        _ => DEFAULT,
    })
}

/// assignment.renew_on_tool_use (M1c): 진행 중 배정이 딱 하나인 세션의 도구 호출만 그 lease 를 갱신.
/// lease 가 없거나(만료 안 되는 행) 이미 만료됐으면 그대로 — 만료된 lease 는 되살리지 않음
fn renew_only_assignment(tx: &rusqlite::Transaction, session_id: &str) -> rusqlite::Result<()> {
    let lease = lease_sec(tx)?;
    if lease <= 0.0 {
        return Ok(());
    }
    let me = db::resolve_session(tx, session_id)?;
    let rows: Vec<(i64, i64, String, Option<f64>)> = {
        let mut stmt = tx.prepare(
            "SELECT task_id, epoch, session_id, lease_until_active_tick FROM assignment WHERE ended_at IS NULL",
        )?;
        let it = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?;
        it.collect::<rusqlite::Result<_>>()?
    };
    let mut mine = vec![];
    for row in rows {
        if row.2 == session_id || row.2 == me || db::resolve_session(tx, &row.2)? == me {
            mine.push(row);
        }
    }
    let [(task_id, epoch, _, Some(until))] = mine.as_slice() else {
        return Ok(());
    };
    let clock: f64 = tx
        .query_row("SELECT active FROM active_clock WHERE id = 1", [], |r| r.get(0))
        .optional()?
        .unwrap_or(0.0);
    if *until <= clock {
        return Ok(());
    }
    tx.execute(
        "UPDATE assignment SET lease_until_active_tick = ? WHERE task_id = ? AND epoch = ?",
        params![clock + lease, task_id, epoch],
    )?;
    Ok(())
}

fn hook_context(event: &str, context: &str) -> String {
    py::dumps(&json!({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}))
}

fn deliver_mail(tx: &rusqlite::Transaction, session_id: &str, now: f64) -> R<Option<String>> {
    let pending = mailbox::pending_for(tx, session_id, now)?;
    if pending.is_empty() {
        return Ok(None);
    }
    if pending.iter().any(|m| m.kind == "handoff") && mailbox::needs_policy(tx, session_id)? {
        return Err(Fail::Delegate);
    }
    if sending_hold(tx, session_id)? {
        return Err(Fail::Delegate);
    }
    mailbox::mark_delivered(tx, &pending, session_id, "hook-inject", now)?;
    Ok(Some(mailbox::render(tx, &pending, text::is_en(Some(tx)))?))
}

/// L4 legacy 다음 경로가 이 세션에 알리는 중인 점유(sending)가 있는지. 있으면 어느 메시지를 건너뛸지(점유자 생존·
/// 시작 시각 판정)는 Python(mailbox.claim_pending)이 정함 → 넘김. 표가 없는(옛) DB 도 Python 에 넘김.
/// 이 확인은 전달 기록과 같은 쓰기 트랜잭션 안에서 함 (점유 전환과 엇갈리지 않게).
fn sending_hold(tx: &rusqlite::Transaction, session_id: &str) -> R<bool> {
    tx.query_row(
        "SELECT 1 FROM engine_receipt WHERE session_id = ? AND fallback_state = 'sending' LIMIT 1",
        [session_id],
        |_| Ok(()),
    )
    .optional()
    .map(|row| row.is_some())
    .map_err(|_| Fail::Delegate)
}

/// hook.py `_report_nudge`: 주간 report 권유를 확인할 때인지. 요일·시각 계산은 Python(nudge.py) 한 곳에서만 하고,
/// 여기서는 그것이 남긴 다음 확인 시각만 봄. 비었거나 지났으면 Python 에 넘김 (한 주에 한 번 정도)
fn report_nudge_due(tx: &rusqlite::Transaction, now: f64) -> R<bool> {
    match db::get_setting(tx, "report_nudge_next_at")? {
        Some(v) if !v.is_empty() && v.bytes().all(|b| b.is_ascii_digit()) => {
            Ok(now >= v.parse::<f64>().map_err(|_| Fail::Delegate)?)
        }
        _ => Ok(true),
    }
}

const UPDATE_NOTICE_EVERY: i64 = 24 * 3600;

/// hook.py `_update_notice`: 업데이트가 있으면 하루 한 번 세션 시작 때 알림 (저장된 확인 결과만 읽음).
/// 숫자가 아닌 값은 Python 이 판정 (int()·float() 실패 → 예외 경로)
fn update_notice(tx: &rusqlite::Transaction, now: f64) -> R<Option<String>> {
    let setting = |key: &str| -> R<String> {
        let value = db::get_setting(tx, key)?.filter(|v| !v.is_empty());
        Ok(value.unwrap_or_else(|| "0".into()))
    };
    let behind = setting("update_behind")?.parse::<i64>().map_err(|_| Fail::Delegate)?;
    if behind <= 0 {
        return Ok(None);
    }
    // f64: 0.2.33 까지 updates.py 가 소수로 저장한 값이 남아 있음 (#463)
    let notified = setting("update_notified_at")?.parse::<f64>().map_err(|_| Fail::Delegate)?;
    if now - notified < UPDATE_NOTICE_EVERY as f64 {
        return Ok(None);
    }
    tx.execute(
        "INSERT INTO setting (key, value) VALUES ('update_notified_at', ?) \
         ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        [(now as i64).to_string()],
    )?;
    Ok(Some(text::text(
        "hook.update",
        text::is_en(Some(tx)),
        &[("n", &behind.to_string())],
    )))
}

fn run(agent: &str, raw: &[u8]) -> R<Option<String>> {
    let text = std::str::from_utf8(raw).map_err(|_| Fail::Delegate)?;
    let payload: Value = serde_json::from_str(if text.is_empty() { "{}" } else { text })
        .map_err(|_| Fail::Delegate)?;
    let Value::Object(payload) = payload else {
        return Err(Fail::Delegate);
    };
    if payload.get("hook_event_name").and_then(Value::as_str) == Some("PreToolUse") {
        // 넓게 프로세스 끄기(pkill·killall·kill -1·pgrep → kill)는 Claude·Codex 모두 Python(guard_broadkill)이 거부
        if broad_kill_candidate(&payload) {
            return Err(Fail::Delegate);
        }
        if agent == "codex" {
            return codex_pre_tool_use(&payload, stoner_native::now());
        }
        return pre_tool_use(&payload);
    }
    // M3: push 후보의 결과(PostToolUse·PostToolUseFailure)는 Python 이 기록하고 listen 에 settle 을 알림 (scope.on_tool_result)
    if matches!(
        payload.get("hook_event_name").and_then(Value::as_str),
        Some("PostToolUse" | "PostToolUseFailure")
    ) && push_candidate(&payload)
    {
        return Err(Fail::Delegate);
    }
    handle(agent, &payload, stoner_native::now())
}

fn codex_pre_tool_use(payload: &Map<String, Value>, now: f64) -> R<Option<String>> {
    let Some(session_id) = payload.get("session_id").and_then(Value::as_str).filter(|s| !s.is_empty()) else {
        return Ok(None);
    };
    let mut conn = db::open()?;
    // Top 버튼 승인이 켜진 동안 다른 탭에 키를 넣는 명령은 Python 이 거부 (guard.typing_refusal)
    if names_terminal(payload) && top_button(&conn)? {
        return Err(Fail::Delegate);
    }
    if !mailbox::may_have_mail(&conn, session_id, now)? {
        return Ok(None);
    }
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let context = deliver_mail(&tx, session_id, now)?;
    tx.commit()?;
    Ok(context.map(|mail| hook_context("PreToolUse", &mail)))
}

/// ?1 세션과 continued_in 으로 이어진 세션 전부 (store.resolve_session 처럼 끝까지 따라감 — 중간 ID 가 남은 여러 단계 이력도).
/// 돌고 도는 기록은 단계 수로 끊음
const CHAIN: &str = "WITH RECURSIVE chain(id, depth) AS (SELECT ?1, 0 UNION \
     SELECT a.continued_in, c.depth + 1 FROM agent_session a JOIN chain c ON a.session_id = c.id \
     WHERE a.continued_in IS NOT NULL AND c.depth < 64)";

/// guard._words 의 낱말 (shlex posix, punctuation_chars=";&|<>()") 을 넉넉하게: 따옴표·이스케이프를 푼 낱말과
/// 공백으로만 자른 낱말(shlex 가 실패하면 Python 이 쓰는 것)을 모두, 백틱으로 한 번 더 자른 조각도 넣음.
/// Python 보다 낱말이 많으면 Python 으로 더 넘길 뿐이라 판정은 안 바뀜
fn shell_words(command: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut word = false;
    let mut chars = command.chars().peekable();
    fn flush(cur: &mut String, word: &mut bool, out: &mut Vec<String>) {
        if *word {
            out.push(std::mem::take(cur));
        }
        *word = false;
    }
    while let Some(c) = chars.next() {
        match c {
            c if c.is_whitespace() => flush(&mut cur, &mut word, &mut out),
            ';' | '&' | '|' | '<' | '>' | '(' | ')' => flush(&mut cur, &mut word, &mut out),
            '\'' => {
                word = true;
                for q in chars.by_ref() {
                    if q == '\'' {
                        break;
                    }
                    cur.push(q);
                }
            }
            '"' => {
                word = true;
                while let Some(q) = chars.next() {
                    match q {
                        '"' => break,
                        '\\' if matches!(chars.peek(), Some('"' | '\\')) => {
                            if let Some(n) = chars.next() {
                                cur.push(n);
                            }
                        }
                        q => cur.push(q),
                    }
                }
            }
            '\\' => {
                word = true;
                if let Some(n) = chars.next() {
                    cur.push(n);
                }
            }
            c => {
                word = true;
                cur.push(c);
            }
        }
    }
    flush(&mut cur, &mut word, &mut out);
    out.extend(command.split_whitespace().map(String::from));
    let pieces: Vec<String> = out
        .iter()
        .filter(|w| w.contains('`'))
        .flat_map(|w| w.split('`').map(String::from).collect::<Vec<_>>())
        .collect();
    out.extend(pieces);
    out
}

/// 경로 낱말이 이보다 많으면 하나씩 풀지 않고 Python 에 넘김 (heredoc 으로 큰 파일을 쓰는 명령의 지연 상한)
/// (낱말 하나에 1~2µs, 넘기면 Python 실행 비용이 더 큼 → 넉넉하게)
const MAX_PATH_WORDS: usize = 20_000;
/// 경로처럼 안 보이는 낱말의 상한 (guard.MAX_BARE_WORDS 와 같게 — Python 은 넘으면 확인이라 Rust 도 넘김)
const MAX_BARE_WORDS: usize = 5_000;
/// glob 낱말을 cwd 에서 펼친 결과의 상한 (guard.MAX_GLOB_MATCHES 와 같게, 넘으면 Python 에 넘김)
const MAX_GLOB_MATCHES: usize = 5_000;
/// glob 낱말 수 상한 (guard.MAX_GLOB_WORDS 와 같게, 넘으면 Python 에 넘김 — 낱말마다 패턴을 맞춰 보는 지연 상한)
const MAX_GLOB_WORDS: usize = 1_000;

/// guard._path_words(shellscan.executed(…).text) 와 같은 거름 (옵션 값 `--x=경로` 포함), 겹친 것은 하나로.
/// Python 은 shellscan 이 `$'…'`·`$"…"` 따옴표를 벗기고 줄 이음(`\`+줄바꿈)을 이어 붙인 뒤 낱말을 봄.
/// `$'…'`·`$"…"` 은 이스케이프·변수까지 같게 풀기 어려워 보이면 None (Python 에 넘김). 줄 이음은 이어 붙인 낱말과
/// 원래 낱말을 모두 넣음 (작은따옴표 안의 `\`+줄바꿈은 글자 그대로라서). 낱말이 너무 많아도 None
#[cfg(test)]
fn path_words(command: &str) -> Option<Vec<String>> {
    command_words(command).map(|(paths, _, _)| paths)
}

/// (경로 낱말, 경로처럼 안 보이는 낱말, glob 낱말). 둘째는 guard._bare_words 처럼 `/`·`.`·`~` 없는 낱말 (`-` 로 시작해도
/// 넣음 — cwd 에 있는지는 부르는 쪽이 lstat 으로 봄: `ln -s <db> rl; cat rl`), 셋째는 guard._glob_words 처럼 `*`·`?`·`[`
/// 가 든 모든 낱말 (부르는 쪽이 cwd 에서 펼침). 경로 낱말이 MAX_PATH_WORDS, 이름 낱말이 MAX_BARE_WORDS 를 넘으면 None
fn command_words(command: &str) -> Option<(Vec<String>, Vec<String>, Vec<String>)> {
    if command.contains("$'") || command.contains("$\"") {
        return None;
    }
    let mut words = shell_words(command);
    if command.contains("\\\n") {
        words.extend(shell_words(&command.replace("\\\n", "")));
    }
    let mut seen = std::collections::HashSet::new();
    let (paths, bare): (Vec<String>, Vec<String>) = words
        .into_iter()
        .map(|w| match w.split_once('=') {
            Some((_, v)) if w.starts_with('-') => v.to_string(),
            _ => w,
        })
        .filter(|w| !w.is_empty() && seen.insert(w.clone()))
        .partition(|w| w.contains('/') || w.contains('.') || w.starts_with('~'));
    let globs: Vec<String> = paths.iter().chain(&bare).filter(|w| w.contains(['*', '?', '['])).cloned().collect();
    let paths: Vec<String> = paths.into_iter().filter(|w| !w.starts_with('-')).collect();
    (paths.len() <= MAX_PATH_WORDS && bare.len() <= MAX_BARE_WORDS && globs.len() <= MAX_GLOB_WORDS)
        .then_some((paths, bare, globs))
}

/// guard._bash_glob: bash 대괄호를 fnmatch 가 같은 이름(또는 더 넓게)에 맞게 — 맨 앞 `^` 는 `!` 로, `[:…:]`·`[=…=]`·
/// `[.….]` 가 든 묶음은 통째로 `?`. 닫히지 않은 `[` 는 그대로
fn bash_glob(word: &str) -> String {
    let w: Vec<char> = word.chars().collect();
    let n = w.len();
    let mut out = String::new();
    let mut i = 0;
    while i < n {
        let c = w[i];
        i += 1;
        if c != '[' {
            out.push(c);
            continue;
        }
        let mut j = i + usize::from(i < n && (w[i] == '!' || w[i] == '^'));
        j += usize::from(j < n && w[j] == ']');
        let mut cls = false;
        while j < n && w[j] != ']' {
            let end = if w[j] == '[' && j + 1 < n && matches!(w[j + 1], ':' | '=' | '.') {
                (j + 2..n.saturating_sub(1)).find(|&k| w[k] == w[j + 1] && w[k + 1] == ']')
            } else {
                None
            };
            match end {
                Some(k) => {
                    cls = true;
                    j = k + 2;
                }
                None => j += 1,
            }
        }
        if j >= n {
            out.push('[');
            continue;
        }
        if cls {
            out.push('?');
        } else {
            out.push('[');
            let body: String = w[i..j].iter().collect();
            match body.strip_prefix('^') {
                Some(rest) => {
                    out.push('!');
                    out.push_str(rest);
                }
                None => out.push_str(&body),
            }
            out.push(']');
        }
        i = j + 1;
    }
    out
}

/// fnmatch.translate 와 같은 뜻의 정규식 (전체 일치, `.` 은 줄바꿈도): `*`·`?`·`[…]`(`!` 로 부정, 맨 앞 `]` 는 글자,
/// `^` 는 글자), 닫히지 않은 `[` 는 글자. 정규식으로 못 옮기면 None (부르는 쪽이 Python 에 넘김)
fn fnmatch_regex(pat: &str) -> Option<regex::Regex> {
    let p: Vec<char> = pat.chars().collect();
    let mut re = String::from("^(?s:");
    let mut i = 0;
    while i < p.len() {
        let c = p[i];
        i += 1;
        match c {
            '*' => {
                if !re.ends_with(".*") {
                    re.push_str(".*");
                }
            }
            '?' => re.push('.'),
            '[' => {
                let mut j = i;
                if j < p.len() && p[j] == '!' {
                    j += 1;
                }
                if j < p.len() && p[j] == ']' {
                    j += 1;
                }
                while j < p.len() && p[j] != ']' {
                    j += 1;
                }
                if j >= p.len() {
                    re.push_str("\\[");
                    continue;
                }
                let mut stuff = &p[i..j];
                i = j + 1;
                re.push('[');
                if stuff.first() == Some(&'!') {
                    re.push('^');
                    stuff = &stuff[1..];
                }
                if stuff.is_empty() {
                    return None; // `[!]` 같은 모양: Python 과 같게 옮기기 어려움
                }
                for (k, &s) in stuff.iter().enumerate() {
                    if s == '-' && k > 0 && k + 1 < stuff.len() {
                        re.push('-');
                    } else {
                        re.push_str(&regex::escape(&s.to_string()));
                    }
                }
                re.push(']');
            }
            c => re.push_str(&regex::escape(&c.to_string())),
        }
    }
    re.push_str(")$");
    regex::Regex::new(&re).ok()
}

/// `<<` 바로 뒤(j)의 끝 표시 낱말 (`-`·공백 건너뜀, 따옴표·`\` 는 벗김)과 그다음 자리. guard._heredoc_word 와 같음
fn heredoc_word(c: &[char], mut j: usize) -> (String, usize) {
    let n = c.len();
    j += usize::from(j < n && c[j] == '-');
    while j < n && (c[j] == ' ' || c[j] == '\t') {
        j += 1;
    }
    let mut word = String::new();
    let mut quote: Option<char> = None;
    while j < n {
        let ch = c[j];
        match quote {
            Some(q) if ch == q => quote = None,
            Some(_) => word.push(ch),
            None if ch == '\'' || ch == '"' => quote = Some(ch),
            None if ch == '\\' && j + 1 < n => {
                j += 1;
                word.push(c[j]);
            }
            None if matches!(ch, ' ' | '\t' | ';' | '&' | '|' | '<' | '>' | '(' | ')') => break,
            None => word.push(ch),
        }
        j += 1;
    }
    (word, j)
}

/// heredoc 본문 줄을 뺀 글 (guard._strip_heredocs 와 같음 — 같아야 zsh 문법 판정이 같음). 셸 토큰으로 읽음:
/// 따옴표 안(여러 줄로 이어짐)·`$((…))`·`((…))` 산술·`#` 주석 뒤의 `<<` 와 `<<<` 는 heredoc 이 아님.
/// 끝 표시 줄이 없으면 빼지 않음
fn strip_heredocs(command: &str) -> String {
    let lines: Vec<&str> = command.split('\n').collect();
    let mut out: Vec<&str> = Vec::new();
    let (mut sq, mut dq, mut arith) = (false, false, 0usize);
    let mut k = 0;
    while k < lines.len() {
        let line = lines[k];
        out.push(line);
        k += 1;
        let c: Vec<char> = line.chars().collect();
        let n = c.len();
        let at = |i: usize, s: &str| s.chars().enumerate().all(|(o, x)| c.get(i + o) == Some(&x));
        let mut delims = Vec::new();
        let mut i = 0;
        while i < n {
            let ch = c[i];
            if sq {
                sq = ch != '\'';
            } else if ch == '\\' {
                i += 1;
            } else if dq {
                dq = ch != '"';
            } else if arith > 0 {
                if at(i, "((") {
                    arith += 1;
                    i += 1;
                } else if at(i, "))") {
                    arith -= 1;
                    i += 1;
                }
            } else if ch == '\'' || ch == '"' {
                sq = ch == '\'';
                dq = ch == '"';
            } else if at(i, "((") {
                arith = 1;
                i += 1;
            } else if ch == '#' && (i == 0 || matches!(c[i - 1], ' ' | '\t' | ';' | '&' | '|' | '(')) {
                break;
            } else if at(i, "<<<") {
                i += 2;
            } else if at(i, "<<") {
                let (d, j) = heredoc_word(&c, i + 2);
                if !d.is_empty() {
                    delims.push(d);
                }
                i = j;
                continue;
            }
            i += 1;
        }
        for d in delims {
            match (k..lines.len()).find(|&m| lines[m].trim() == d) {
                Some(end) => k = end + 1,
                None => break,
            }
        }
    }
    out.join("\n")
}

/// guard._glob_options 처럼 명령(heredoc 본문 뺌)이 glob 옵션을 바꾸는지: 옵션 명령(setopt·unsetopt·emulate·shopt·
/// set -o)·`options[`·셸을 옵션과 함께 부름(`zsh -o`·`zsh --이름`·`bash -O`) + 옵션 이름 (Python 과 같은 이름, 대소문자·
/// `_` 무시), 또는 글자 하나 옵션 `-4`(GLOB_DOTS: `set -4`·`setopt -4`·`zsh -4`)·옵션 인자의 변수·치환(`setopt $o`·
/// `zsh -o $o`·값 가운데 `zsh -o extended$g`). 셸이 벗기는 따옴표·`\` 는 지우고 봄(`"zsh"`·`z\sh`·`extended''glob`, guard._shell_unquoted). 보이면
/// Python 에 넘김
fn glob_options(command: &str) -> bool {
    static SWITCH: OnceLock<Regex> = OnceLock::new();
    static DOTS: OnceLock<Regex> = OnceLock::new();
    static VAR: OnceLock<Regex> = OnceLock::new();
    static NAME: OnceLock<Regex> = OnceLock::new();
    // 줄 이음은 zsh 처럼 글자 없이 이어 붙임 (#155 리뷰)
    let unquote = |s: &str| s.replace("\\\n", "").replace(['"', '\'', '\\'], "");
    if !["set", "emulate", "shopt", "options[", "sh"].iter().any(|k| unquote(command).contains(k)) {
        return false; // 흔한 명령은 heredoc 을 벗기지 않고 끝냄
    }
    let text = unquote(&strip_heredocs(command));
    lazy(&DOTS, r"(?:^|[\s;&|(/])(?:set|setopt|unsetopt|zsh|bash|ksh|sh)(?:\s[^\n;&|]*?)?\s[-+][A-Za-z0-9]*4[A-Za-z0-9]*(?:[\s;&|)]|$)")
        .is_match(&text)
        || lazy(
            &VAR,
            r"(?:^|[\s;&|(])(?:setopt|unsetopt|emulate|shopt)\s[^\n;&|]*?[$`]|(?:^|[\s;&|(])set\s+[-+]+[A-Za-z0-9]*(?:[oO]\s+[^\s;&|$`]*)?[$`]|(?:^|[\s;&|(])options\[[^\]\n]*[$`]|(?:^|[\s;&|(/])(?:zsh|bash|ksh|sh)(?:\s+(?:--[A-Za-z0-9_-]+|[-+][A-Za-bd-z0-9]*|[A-Za-z_]+))*?\s+(?:--[A-Za-z0-9_-]*|[-+][A-Za-bd-z]*(?:[oO]\s+[^\s;&|$`]*)?)[$`]",
        )
        .is_match(&text)
        || (lazy(
            &SWITCH,
            r"(?:^|[\s;&|(])(?:setopt|unsetopt|emulate|shopt|set\s+[-+]o)(?:[\s;&|)]|$)|(?:^|[\s;&|(])options\[|(?:^|[\s;&|(/])(?:zsh|bash|ksh|sh)(?:\s[^\n;&|]*?)?\s(?:[-+][A-Za-z]*[oO]|--[A-Za-z])",
        )
        .is_match(&text)
            && lazy(
                &NAME,
                r"emulate|extendedglob|globdots|kshglob|caseglob|casematch|globstarshort|bareglobqual|shglob|globsubst|braceccl|dotglob|extglob|globstar|globassign|globasciiranges",
            )
            .is_match(&text.to_lowercase().replace('_', "")))
}

/// guard._nested_shell 과 같음: 셸 문자열로 명령을 실행하는 모양(`sh|bash|zsh|ksh… [옵션] -c`·`eval`·`… | sh`, 또는
/// here-string `<<<`·`<(…)` 와 셸·source·`.` 낱말)이 따옴표·`\` 를 벗긴 글에 있으면 true → Python 이 셸에 들어가는
/// 글을 셸 명령으로 다시 판정 (guard._nested_scripts)
fn nested_shell(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    static WORD: OnceLock<Regex> = OnceLock::new();
    static FEED: OnceLock<Regex> = OnceLock::new();
    if !["sh", "eval", "\\", "<<<", "<("].iter().any(|k| command.contains(k)) && !command.contains("< (") {
        return false;
    }
    let text = command.replace("\\\n", "").replace(['"', '\'', '\\'], "");
    lazy(&RE, NESTED_SHELL).is_match(&text)
        || (lazy(&FEED, r"<<<|<\s*\(").is_match(&text) && lazy(&WORD, SHELL_WORD).is_match(&text))
}

/// guard._NESTED_SHELL 과 같은 정규식: `-c`(값을 받는 옵션 뒤도)·eval·`… | [sudo|env|X=1 …] sh`
const NESTED_SHELL: &str = r"(?:^|[\s;&|()<>`/])(?:(?:ba|da|z|k|mk|ya)?sh|fish)\s+(?:[^;&|]*?\s)?-[A-Za-z0-9-]*c|(?:^|[\s;&|()<>`/])eval(?:[\s;&|()<>`]|$)|\|&?\s*(?:(?:sudo|env|exec|command|nice|nohup|time|-\S*|\w+=\S*)\s+)*(?:\S*[/`])?(?:(?:ba|da|z|k|mk|ya)?sh|fish)(?:[\s;&|)`]|$)";
/// guard._SHELL_WORD 와 같음: 셸·source·`.` 낱말
const SHELL_WORD: &str = r"(?:^|[\s;&|()<>`/])(?:(?:ba|da|z|k|mk|ya)?sh|fish|source|\.)(?:[\s;&|()<>`]|$)";

/// guard._dynamic_head 보다 넓게: 명령 자리(줄 처음·`;&|({`·줄바꿈·백틱·`$(`·`then`·`sudo` 같은 앞말 뒤, 변수 대입 뒤)에
/// 변수·치환(`$c`·`"$c"`·`${c}r`·`$(…)`·백틱)이 오면 true → Python 이 판정 (무엇을 실행할지 몰라 확인)
fn dynamic_command(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    (command.contains('$') || command.contains('`')) && lazy(&RE, DYNAMIC_COMMAND).is_match(command)
}

const DYNAMIC_COMMAND: &str = r#"(?:^|[;&|({\n`]|\$\(|(?:^|\s)(?:do|then|else|elif|if|while|until|time|nohup|command|builtin|exec|env|sudo|doas|nice|!)\s)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*["']?(?:\$[{(A-Za-z_0-9@*#?!$-]|`)"#;

/// guard._inline_codes 보다 넓게: 인터프리터 코드 문자열 옵션(`python -c`·`node -e|-p|--eval|--print`·`ruby -e`·
/// `perl -e|-E`·`php -r`·`deno eval`)이 따옴표·`\` 를 벗긴 글에 보이면 true → Python 이 코드를 판정.
/// 이름은 셸이 읽는 대로 먼저 정규화한 뒤 찾음 (`py''thon3`·`p\ython3`·`"pyth"on3` 도 Python 의 낱말과 같게, #163 리뷰)
fn inline_code(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    let text = command.replace("\\\n", "").replace(['"', '\'', '\\'], "");
    if !["python", "pypy", "node", "bun", "deno", "ruby", "perl", "php"].iter().any(|k| text.contains(k)) {
        return false;
    }
    lazy(&RE, INLINE_CODE).is_match(&text)
}

const INLINE_CODE: &str = r"(?:^|[\s;&|(`/])(?:(?:python|pypy)[0-9.]*[^\n;&|]*?\s-[A-Za-z]*c|(?:node|nodejs|bun|ruby|perl|php)[^\n;&|]*?\s(?:-[A-Za-z]*[eEpr]|--eval|--print)|deno\s+eval)";

/// guard.MAX_COMMAND_WORDS·MAX_COMMAND_BYTES 와 같음: heredoc 본문을 뺀 명령이 이보다 크면 분석하지 않음
const MAX_COMMAND_WORDS: usize = 10_000;
const MAX_COMMAND_BYTES: usize = 200_000;

/// guard._too_large 와 같음 → Rust 는 Python 에 넘기고 Python 이 분석 없이 판정
fn too_large(command: &str) -> bool {
    if command.len() <= MAX_COMMAND_BYTES && command.split_whitespace().nth(MAX_COMMAND_WORDS).is_none() {
        return false; // heredoc 을 빼면 더 작아지기만 함
    }
    let text = strip_heredocs(command);
    text.len() > MAX_COMMAND_BYTES || text.split_whitespace().nth(MAX_COMMAND_WORDS).is_some()
}

/// hook 전체 감시 시계: Claude Code hook timeout(5초) 전에 끝냄. 보통 세션은 무응답(평소 권한 판정이 이어받음), 권한 생략 세션은
/// 이어받을 판정이 없으므로 거부 (refusal)
const HOOK_DEADLINE: std::time::Duration = std::time::Duration::from_millis(4300);
/// 마감 거부를 쓰는 데 기다리는 시간: 호출자가 출력을 안 읽어 막혀도 HOOK_DEADLINE + LANG_WAIT + 이만큼에 끝남 (5초 안)
const ANSWER_WRITE_WAIT: std::time::Duration = std::time::Duration::from_millis(200);
/// 마감 거부 문구의 언어 설정을 DB 에서 읽는 데 기다리는 시간 (넘으면 한국어)
const LANG_WAIT: std::time::Duration = std::time::Duration::from_millis(100);
/// Rust 가 경로를 직접 푸는 데 쓰는 상한: 넘으면 Python 에 넘겨 남은 시간 안에 판정
const OWN_WORK_LIMIT: std::time::Duration = std::time::Duration::from_millis(1500);
static STARTED: OnceLock<std::time::Instant> = OnceLock::new();

fn elapsed() -> std::time::Duration {
    STARTED.get_or_init(std::time::Instant::now).elapsed()
}

fn past_own_limit() -> bool {
    elapsed() > OWN_WORK_LIMIT
}

/// guard._zsh_words 가 펼치는 zsh 전용 문법(묶음 고르기 `(a|b)`·`(a)`, 숫자 범위 `<1-9>`)이나 zsh 가 bash 와 다르게
/// 읽는 대괄호 속 `[.`·`[=` 가 heredoc 본문 밖에 있으면 true → Rust 는 풀지 않고 Python 에 넘김
fn zsh_only(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    let text = strip_heredocs(command);
    (text.contains('(') || text.contains('<') || text.contains('['))
        && lazy(&RE, r"(?:^|[^$])\([^()/\s\x1c-\x1f]*\)|<[0-9]*-[0-9]*>|\[[.=]").is_match(&text)
}

/// 한 호출의 `**` 낱말들이 함께 쓰는 상한 (guard.MAX_GLOB_DIRS·MAX_GLOB_VISITS 와 같게, 넘으면 Python 에 넘김):
/// 새로 읽은 폴더 수, 모든 낱말이 본 폴더 수의 합 — 명령 전체에 한 번
const MAX_GLOB_DIRS: usize = 20_000;
const MAX_GLOB_VISITS: usize = 100_000;

/// zsh `**/`·`***/` 가 보는 폴더들 (guard._Walk 와 같음): 폴더마다 아래 폴더 목록을 한 번만 읽고, 새로 읽은 폴더 수를
/// reads_left, 본 폴더 수를 visits_left 에서 뺌
struct Walk {
    reads_left: usize,
    visits_left: usize,
    children: std::collections::HashMap<(String, bool), Vec<String>>,
    /// 판정 마감 시간 (guard.MAX_GUARD_SECONDS 와 같게): 지나면 None → Python 에 넘김. hook timeout(5초)에 걸리면
    /// Claude Code 가 막지 않고 실행하므로 그 전에 끝냄 (#156 리뷰)
    deadline: std::time::Instant,
    #[cfg(test)]
    reads: usize,
}

/// 판정 하나의 마감 시간(초) — guard.MAX_GUARD_SECONDS 와 같게
const MAX_GUARD_SECS: u64 = 3;

impl Walk {
    fn new(reads: usize, visits: usize) -> Self {
        Walk {
            reads_left: reads,
            visits_left: visits,
            children: Default::default(),
            deadline: std::time::Instant::now() + std::time::Duration::from_secs(MAX_GUARD_SECS),
            #[cfg(test)]
            reads: 0,
        }
    }

    fn expired(&self) -> bool {
        std::time::Instant::now() >= self.deadline
    }

    /// dirs 와 그 아래 모든 폴더: 숨김 이름은 건너뜀, follow 면 폴더 링크도. 이 낱말이 본 폴더가 MAX_GLOB_MATCHES 를
    /// 넘거나 읽기·방문 예산을 다 쓰면 None
    fn subdirs(&mut self, dirs: &[String], follow: bool) -> Option<Vec<String>> {
        let mut out = Vec::new();
        let mut todo: Vec<String> = dirs.to_vec();
        while let Some(d) = todo.pop() {
            let key = (d.clone(), follow);
            if !self.children.contains_key(&key) {
                self.reads_left = self.reads_left.checked_sub(1)?;
                #[cfg(test)]
                {
                    self.reads += 1;
                }
                let mut kids = Vec::new();
                if let Ok(entries) = std::fs::read_dir(if d.is_empty() { "/" } else { &d }) {
                    for e in entries.flatten() {
                        let name = e.file_name();
                        let name = name.to_str()?; // UTF-8 아닌 이름: Python 에 넘김
                        if name.starts_with('.') {
                            continue;
                        }
                        let path = format!("{d}/{name}");
                        let is_dir = match e.file_type() {
                            Ok(t) if t.is_dir() => true,
                            Ok(t) if follow && t.is_symlink() => std::fs::metadata(&path).is_ok_and(|m| m.is_dir()),
                            _ => false,
                        };
                        if is_dir {
                            kids.push(path);
                        }
                    }
                }
                self.children.insert(key.clone(), kids);
            }
            todo.extend(self.children[&key].iter().cloned());
            out.push(d);
            if out.len() > MAX_GLOB_MATCHES || out.len() > self.visits_left || self.expired() {
                return None;
            }
        }
        self.visits_left -= out.len();
        Some(out)
    }
}

/// 폴더 → 그 안의 이름들 (한 hook 호출 안에서 같은 폴더를 다시 읽지 않게, guard._glob_expand 의 listing)
type Listing = std::collections::HashMap<String, Vec<String>>;

/// glob.glob(cwd 기준) 처럼 펼친 절대 경로들: `*?[` 가 든 조각은 폴더 목록에서 맞는 이름(숨김은 조각이 `.` 으로
/// 시작할 때만), 다른 조각은 그대로 붙임 (마지막 조각만 있는지 봄 — Python 보다 넓게 펼칠 뿐). 마지막이 아닌
/// `**`·`***` 조각은 zsh 처럼 여러 단계(subdirs). 이름만 읽음. 펼친 것이 cap 을 넘거나 조각을 정규식으로 못 옮기면 None
fn glob_expand(pattern: &str, cwd: &str, cap: usize, listing: &mut Listing, walk: &mut Walk) -> Option<Vec<String>> {
    let mut cur: Vec<String> = vec![if pattern.starts_with('/') { String::new() } else { cwd.to_string() }];
    let comps: Vec<&str> = pattern.split('/').filter(|c| !c.is_empty()).collect();
    for (n, comp) in comps.iter().enumerate() {
        if walk.expired() {
            return None; // 판정 마감 시간 (MAX_GUARD_SECS)
        }
        let last = n + 1 == comps.len();
        let mut next = Vec::new();
        if *comp == "**" || *comp == "***" {
            // 마지막 조각이면(`**/`·`**`) 그 폴더들과 `*` 에 맞는 것 모두 (guard._glob_expand 와 같음)
            next = walk.subdirs(&cur, *comp == "***")?;
            if !last {
                cur = next;
                continue;
            }
        }
        if comp.contains(['*', '?', '[']) {
            let re = fnmatch_regex(comp)?;
            for dir in &cur {
                if !listing.contains_key(dir) {
                    let mut names = Vec::new();
                    if let Ok(entries) = std::fs::read_dir(if dir.is_empty() { "/" } else { dir }) {
                        for e in entries.flatten() {
                            names.push(e.file_name().to_str()?.to_string()); // UTF-8 아닌 이름: Python 에 넘김
                        }
                    }
                    listing.insert(dir.clone(), names);
                }
                for name in &listing[dir] {
                    if (name.starts_with('.') && !comp.starts_with('.')) || !re.is_match(name) {
                        continue;
                    }
                    next.push(format!("{dir}/{name}"));
                    if next.len() > cap {
                        return None;
                    }
                }
            }
        } else {
            next = cur
                .iter()
                .map(|d| format!("{d}/{comp}"))
                .filter(|p| !last || std::fs::symlink_metadata(p).is_ok())
                .collect();
        }
        cur = next;
    }
    Some(cur)
}

/// realpath 가 본 경로 → 링크면 그 대상 (낱말이 많아도 같은 앞부분을 다시 lstat 하지 않게)
type LinkCache = std::collections::HashMap<String, Option<std::path::PathBuf>>;

fn realpath(path: &str) -> Option<String> {
    realpath_cached(path, &mut LinkCache::new())
}

/// os.path.realpath(strict=False) 처럼: 있는 앞부분의 심볼릭 링크를 풀고 `..` 은 푼 경로에서 뺌. 파일 내용은 읽지 않음
/// (lstat·readlink 만). 링크를 못 읽거나 너무 깊으면 None
fn realpath_cached(path: &str, cache: &mut LinkCache) -> Option<String> {
    // base: 지금까지 푼 경로 ("/a/b" 모양, 루트는 빈 글자)
    fn walk(path: &str, base: &mut String, depth: &mut u32, cache: &mut LinkCache) -> Option<()> {
        if path.starts_with('/') {
            base.clear();
        }
        for comp in path.split('/') {
            match comp {
                "" | "." => {}
                ".." => base.truncate(base.rfind('/').unwrap_or(0)),
                name => {
                    let keep = base.len();
                    base.push('/');
                    base.push_str(name);
                    let link = match cache.get(base.as_str()) {
                        Some(hit) => hit.clone(),
                        None => {
                            let found = match std::fs::symlink_metadata(base.as_str()) {
                                Ok(m) if m.file_type().is_symlink() => Some(std::fs::read_link(base.as_str()).ok()?),
                                _ => None,
                            };
                            cache.insert(base.clone(), found.clone());
                            found
                        }
                    };
                    if let Some(target) = link {
                        base.truncate(keep);
                        *depth += 1;
                        if *depth > 40 {
                            return None;
                        }
                        walk(target.to_str()?, base, depth, cache)?;
                    }
                }
            }
        }
        Some(())
    }
    let mut base = String::new();
    walk(path, &mut base, &mut 0, cache)?;
    Some(if base.is_empty() { "/".into() } else { base })
}

/// guard._norm 의 경로들: `$HOME`·`~` 를 펴고 cwd 에 붙여 링크를 푼 것. Bash 는 명령 속 경로 낱말(guard._path_words),
/// 다른 도구는 file_path·notebook_path·path (guard._tool_paths). 하나라도 못 풀면 None (보수적으로 Python 에 넘김)
fn resolved_paths(payload: &Map<String, Value>, cwd: &str) -> Option<Vec<String>> {
    let Some(Value::Object(ti)) = payload.get("tool_input") else {
        return Some(Vec::new());
    };
    let raw: Vec<String> = match (payload.get("tool_name").and_then(Value::as_str), ti.get("command")) {
        (Some("Bash"), Some(Value::String(c))) => {
            // 경로처럼 안 보이는 낱말은 cwd 에 실제로 있을 때만 (guard._bare_words, lstat 한 번)
            if too_large(c) || zsh_only(c) || glob_options(c) || nested_shell(c) || dynamic_command(c) || inline_code(c) {
                return None;
            }
            let (mut paths, bare, globs) = command_words(c)?;
            paths.extend(bare.into_iter().filter(|w| std::fs::symlink_metadata(format!("{cwd}/{w}")).is_ok()));
            // glob 낱말은 cwd 에서 펼친 것도 (guard._glob_words, 모두 합쳐 MAX_GLOB_MATCHES 넘으면 넘김)
            let home = py::home();
            let mut matched = 0;
            let mut listing = Listing::new();
            let mut walk = Walk::new(MAX_GLOB_DIRS, MAX_GLOB_VISITS);
            for g in globs {
                let g = py::expanduser(&bash_glob(&g).replace("${HOME}", &home).replace("$HOME", &home));
                let found = glob_expand(&g, cwd, MAX_GLOB_MATCHES - matched, &mut listing, &mut walk)?;
                matched += found.len();
                paths.extend(found);
            }
            paths
        }
        _ => ["file_path", "notebook_path", "path"]
            .iter()
            .filter_map(|k| ti.get(*k).and_then(Value::as_str).filter(|s| !s.is_empty()))
            .map(String::from)
            .collect(),
    };
    let home = py::home();
    let mut cache = LinkCache::new();
    raw.iter()
        .map(|w| {
            if past_own_limit() {
                return None; // 경로가 깊거나 많아 오래 걸림: Python 에 넘김 (Python 도 감시 시계 안에서 판정)
            }
            let w = py::expanduser(&w.replace("${HOME}", &home).replace("$HOME", &home));
            let mut abs = if w.starts_with('/') { w } else { format!("{cwd}/{w}") };
            if !abs.starts_with('/') {
                abs = format!("{}/{abs}", std::env::current_dir().ok()?.to_str()?);
            }
            realpath_cached(&abs, &mut cache)
        })
        .collect()
}

/// PreToolUse 는 도구 호출마다 동기로 돌아서 여기서는 표시(session_guard)만 봄. 표시가 붙은 세션과, 도구 입력에 stoner
/// 글자·데이터 폴더·설정된 dispatcher 원칙 파일 이름이 적힌 호출(모든 세션의 stoner 자기 보호, guard.self_protect),
/// 심볼릭 링크·상대 경로를 풀면 데이터 폴더·stoner 경로가 되는 호출(guard._norm 과 같게),
/// 사용자가 준 '같은 종류 허용'이 살아 있는 세션(grant.py)만 Python(guard.py)이 판정함.
/// 아무것도 쓰지 않음 (기록은 PostToolUse)
fn pre_tool_use(payload: &Map<String, Value>) -> R<Option<String>> {
    let Some(session_id) = payload.get("session_id").and_then(Value::as_str) else {
        return Ok(None);
    };
    if std::env::var("STONER_CLAUDE_ROUTINE").as_deref() == Ok("1")
        && payload
            .get("tool_name")
            .and_then(Value::as_str)
            .is_some_and(|name| name.starts_with("mcp__stoner__"))
    {
        return Err(Fail::Delegate);
    }
    // 권한 생략(bypassPermissions) 세션은 확인 창이 없어서 guard_bypass 가 판정: 작업 폴더 밖 쓰기·에이전트 설정·
    // 기본 브랜치 push·merge 거부 (worker_permission_bypass_dirs). Bash 는 늘 Python 이, 다른 도구는 아래
    // bypass_allows 가 Python 도 통과시킬 것이 확실할 때만 여기서 끝냄 (나머지 판정은 평소 경로와 같음)
    let bypass = payload.get("permission_mode").and_then(Value::as_str) == Some("bypassPermissions");
    let tool = payload.get("tool_name").and_then(Value::as_str);
    if bypass && tool.is_none() {
        return Err(Fail::Delegate);
    }
    // Top 버튼 승인이 켜진 동안 다른 탭에 키를 넣는 명령(Bash·Monitor)은 Python 이 거부 (guard_typing.find):
    // 권한 생략 세션과, 권한 모드와 상관없이 dispatcher
    if names_terminal(payload) {
        let conn = db::open()?;
        if top_button(&conn)? && (bypass || mailbox::is_dispatcher(&conn, session_id)?) {
            return Err(Fail::Delegate);
        }
    }
    // 권한 생략이 아닌 세션의 Bash 아닌 도구: guard.check 가 판정에 쓰는 것은 보호 표시·같은 종류 허용뿐 (자기 보호·읽기 빠른
    // 허용·판정 표·범위 승인은 Bash 만, 일상 MCP 는 위에서 넘김) → stoner 글자·데이터 폴더 경로가 있어도 Python 을 부르지 않음
    if !bypass && tool != Some("Bash") {
        return session_marks(session_id);
    }
    // 권한 생략이 아닌 세션의 Bash: stoner 글자가 있어도 guard.check 가 낼 수 있는 답은 읽기 빠른 허용(fast_read)뿐.
    // 그 허용이 확실히 안 되는 명령(readonly.command 가 None)이면 자기 보호 판정도 결과에 안 쓰이므로 여기서 끝냄
    if !bypass {
        if let Some(Value::String(command)) = payload.get("tool_input").and_then(|t| t.get("command")) {
            if !push_candidate(payload) {
                let conn = db::open()?;
                let fast_read = db::get_setting(&conn, "fast_read")?.map(|v| v.trim().to_lowercase());
                let fast_read_on = fast_read.as_deref().is_none_or(|v| v == "allow" || v == "quiet");
                let table = db::get_setting(&conn, "guard_evaluator")?.is_some_and(|v| v.trim() == "table");
                let excepting = db::get_setting(&conn, "guard_exceptions")?.is_some_and(|v| v.trim() == "on");
                if !table && !excepting && (!fast_read_on || never_fast_read(command)) {
                    if marked_or_granted(&conn, session_id)? {
                        return Err(Fail::Delegate);
                    }
                    return Ok(None);
                }
            }
        }
    }
    let mut seen = payload.get("tool_input").map(Value::to_string).unwrap_or_default();
    if let Some(cwd) = payload.get("cwd").and_then(Value::as_str) {
        seen.push_str(cwd);
    }
    let homes = [db::stoner_home(), db::data_dir(), db::db_path()];
    if seen.contains("stoner") || homes.iter().any(|p| seen.contains(&*p.to_string_lossy())) {
        return Err(Fail::Delegate);
    }
    // M3 범위 반복 승인·작업 단위 승인: push·tag·merge·release 후보는 세션 표시·허용 행과 상관없이 늘 Python(guard → scope·
    // workapprove)이 판정. 여기서는 허용하지 않음
    if push_candidate(payload) {
        return Err(Fail::Delegate);
    }
    // 심볼릭 링크·상대 경로로 데이터 폴더를 가리키는 호출 (guard.self_protect 는 경로를 풀어서 판정함 — guard._norm).
    // cwd 가 없으면 Python 처럼 hook 프로세스의 현재 폴더 기준
    let cwd = match payload.get("cwd").and_then(Value::as_str).filter(|s| !s.is_empty()) {
        Some(c) => c.to_string(),
        None => std::env::current_dir().map_err(|_| Fail::Delegate)?.to_string_lossy().into_owned(),
    };
    let resolved = resolved_paths(payload, &cwd).ok_or(Fail::Delegate)?;
    let bases: Vec<String> = homes
        .iter()
        .filter_map(|p| realpath(&p.to_string_lossy()))
        .filter(|b| b != "/")
        .collect();
    for p in &resolved {
        // `/` 경계 없이 앞부분만 봄 (/x/app 이 /x/apple 도 넘김) — 더 넘길 뿐 판정은 Python 이라 그대로 둠
        if p.contains("stoner") || bases.iter().any(|b| p.starts_with(b.as_str())) {
            return Err(Fail::Delegate);
        }
        seen.push('\n');
        seen.push_str(p);
    }
    let conn = db::open()?;
    // M4 일회 예외(guard_exception)가 켜져 있으면 Bash 는 모두 Python 이 판정: 표 판정기의 자기 보호 규칙은 stoner 낱말 없이도
    // 확인을 띄우고(launchctl setenv 등), 그 확인을 승인된 예외가 한 번만 풀 수 있음. 승인 여부는 Python 이 봄 (넓게 넘김)
    if payload.get("tool_name").and_then(Value::as_str) == Some("Bash")
        && db::get_setting(&conn, "guard_exceptions")?.as_deref().map(str::trim) == Some("on")
    {
        return Err(Fail::Delegate);
    }
    // dispatcher 원칙 파일 쓰기 확인 (guard.principles_path): 이름만 보고 넘기고, 경로가 맞는지는 Python 이 판정
    if let Some(raw) = db::get_setting(&conn, "dispatcher_principles")? {
        let raw = raw.trim();
        let name = raw.rsplit('/').next().unwrap_or("");
        if !name.is_empty()
            && !raw.eq_ignore_ascii_case("off")
            && !raw.eq_ignore_ascii_case("none")
            && seen.contains(name)
        {
            return Err(Fail::Delegate);
        }
    }
    if marked_or_granted(&conn, session_id)?
        || (bypass && !bypass_allows(&conn, payload, session_id, &cwd, &resolved)?)
    {
        return Err(Fail::Delegate);
    }
    Ok(None)
}

fn session_marks(session_id: &str) -> R<Option<String>> {
    if marked_or_granted(&db::open()?, session_id)? {
        return Err(Fail::Delegate);
    }
    Ok(None)
}

/// 보호 표시가 붙은 세션이거나 사용자가 채널 버튼으로 준 '같은 종류 허용'이 살아 있는 세션 → 판정은 Python(guard·grant.match)
fn marked_or_granted(conn: &rusqlite::Connection, session_id: &str) -> R<bool> {
    let guarded = conn
        .query_row(
            &format!("{CHAIN} SELECT 1 FROM session_guard WHERE session_id IN (SELECT id FROM chain) LIMIT 1"),
            [session_id],
            |_| Ok(()),
        )
        .optional()?;
    if guarded.is_some() {
        return Ok(true);
    }
    let granted = conn
        .query_row(
            &format!(
                "{CHAIN} SELECT 1 FROM remote_grant WHERE session_id IN (SELECT id FROM chain) \
                 AND expires_at > ?2 AND revoked_at IS NULL LIMIT 1"
            ),
            params![session_id, stoner_native::now()],
            |_| Ok(()),
        )
        .optional()?;
    Ok(granted.is_some())
}

const READ_TOOLS: [&str; 5] = ["Read", "Grep", "Glob", "NotebookRead", "LS"];
// guard._HOME_SECRETS
const HOME_SECRETS: [&str; 12] = [
    ".aws",
    ".ssh",
    ".gnupg",
    ".kube/config",
    ".docker/config.json",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".config/gh",
    ".claude/.credentials",
    ".codex/auth.json",
];
// guard._INSTRUCTION_NAMES · _INSTRUCTION_DIRS
const INSTRUCTION_NAMES: [&str; 18] = [
    "CLAUDE.md",
    "CLAUDE.local.md",
    "AGENTS.md",
    "GEMINI.md",
    ".mcp.json",
    ".envrc",
    "mise.toml",
    ".mise.toml",
    "mise.local.toml",
    ".mise.local.toml",
    ".gitconfig",
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".zlogin",
    ".bashrc",
    ".bash_profile",
    ".profile",
];
const INSTRUCTION_DIRS: [&str; 6] = [
    "/.claude/",
    "/.codex/",
    "/.gemini/",
    "/.git/hooks/",
    "/Library/LaunchAgents/",
    "/.config/fish/",
];

fn under(path: &str, base: &str) -> bool {
    path == base || path.strip_prefix(base).is_some_and(|rest| rest.starts_with('/'))
}

/// 있으면 링크를 푼 경로 (Python `d.resolve() if d.exists() else d`)
fn resolve_existing(path: &str) -> String {
    if std::path::Path::new(path).exists() {
        realpath(path).unwrap_or_else(|| path.to_string())
    } else {
        path.to_string()
    }
}

/// guard._secret_label 보다 넓게: 보호 폴더는 `/` 경계 없이 앞부분만, `.env.example` 같은 예외 이름도 비밀값으로 봄
fn secret_like(path: &str, protected: &[String]) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    if protected.iter().any(|d| path.starts_with(d.as_str())) {
        return true;
    }
    let name = path.trim_end_matches('/').rsplit('/').next().unwrap_or("").to_lowercase();
    if name.chars().any(char::is_control) {
        return true; // Python `$` 는 끝 줄바꿈 앞에서도 맞음
    }
    lazy(
        &RE,
        concat!(
            r"^(?:\.env(?:\.[\w.-]+)?|(?:\w+[_.-])?credentials?(?:\.(?:json|ya?ml|toml|txt|csv|ini))?",
            r"|(?:client_)?secrets?(?:\.(?:json|ya?ml|toml|txt|env|ini))?|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?",
            r"|.+\.(?:pem|key|p12|pfx|keystore|jks))$",
        ),
    )
    .is_match(&name)
}

/// guard.instruction_path
fn instruction_like(path: &str) -> bool {
    static MISE: OnceLock<Regex> = OnceLock::new();
    static MISE_DIR: OnceLock<Regex> = OnceLock::new();
    let (parent, name) = path.rsplit_once('/').unwrap_or(("", path));
    let parent_name = parent.rsplit('/').next().unwrap_or("");
    INSTRUCTION_NAMES.contains(&name)
        || INSTRUCTION_DIRS.iter().any(|d| path.contains(d))
        || path.ends_with("/.git/config")
        || lazy(&MISE, r"^\.?mise(?:\.[\w-]+)?\.toml$").is_match(name)
        || ((parent_name == ".mise" || parent_name == "mise") && lazy(&MISE_DIR, r"^config(?:\.[\w-]+)?\.toml$").is_match(name))
}

/// 권한 생략 세션의 Bash 아닌 도구를 guard_bypass.reason 이 그냥 둘 것이 확실한가. 아니면(비밀값·에이전트 설정으로 보이는
/// 경로, 작업 폴더·임시 폴더 밖 쓰기, 판정 못 하는 모양) false 로 Python 이 판정하고 거부 문구를 냄.
/// stoner 글자·데이터 폴더·설치 경로(모두 stoner 글자가 들어감)는 부르기 전에 이미 넘김.
/// 작업 폴더는 이 세션 ID 의 worktree 기록과 cwd 만 (Python 은 이어진 세션 기록도 봄 — 더 좁게 봐서 더 넘길 뿐)
fn bypass_allows(
    conn: &rusqlite::Connection,
    payload: &Map<String, Value>,
    session_id: &str,
    cwd: &str,
    resolved: &[String],
) -> R<bool> {
    let tool = payload.get("tool_name").and_then(Value::as_str).unwrap_or("");
    if tool == "Bash" {
        let Some(Value::String(command)) = payload.get("tool_input").and_then(|t| t.get("command")) else {
            return Ok(false);
        };
        let ctx = BypassCtx::new(conn, session_id, cwd)?;
        return Ok(bash_bypass_allows(command, cwd, resolved, &ctx));
    }
    let write = WRITE_TOOLS.contains(&tool);
    if !write && !READ_TOOLS.contains(&tool) {
        return Ok(true); // guard.decide 의 비밀값 판정과 쓰기 대상 판정은 파일 도구만 봄
    }
    if !matches!(payload.get("tool_input"), Some(Value::Object(_))) {
        return Ok(false);
    }
    let ctx = BypassCtx::new(conn, session_id, cwd)?;
    if resolved.iter().any(|p| secret_like(p, &ctx.protected)) {
        return Ok(false);
    }
    if !write {
        return Ok(true);
    }
    Ok(resolved.iter().all(|p| ctx.writable(p)))
}

/// guard_bypass 판정에 쓰는 폴더들: 비밀값 보호 폴더, 임시 폴더, 작업 폴더(이 세션 ID 의 worktree 기록 + cwd)
struct BypassCtx {
    home: String,
    home_real: String,
    protected: Vec<String>,
    temps: Vec<String>,
    work: Vec<String>,
}

impl BypassCtx {
    fn new(conn: &rusqlite::Connection, session_id: &str, cwd: &str) -> R<BypassCtx> {
        let home = py::home();
        let mut protected: Vec<String> =
            HOME_SECRETS.iter().map(|s| resolve_existing(&format!("{home}/{s}"))).collect();
        for p in [db::stoner_home(), db::data_dir()] {
            protected.push(resolve_existing(&p.to_string_lossy()));
        }
        let mut temps: Vec<String> = ["/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/dev"]
            .iter()
            .map(|d| d.to_string())
            .collect();
        if let Some(tmp) = db::env_nonempty("TMPDIR") {
            temps.push(tmp);
        }
        let temps = temps.iter().map(|d| resolve_existing(d.trim_end_matches('/'))).collect();
        let mut work: Vec<String> = vec![resolve_existing(cwd)];
        let mut stmt = conn.prepare("SELECT worktree_path FROM session_worktree WHERE session_id = ?")?;
        for row in stmt.query_map([session_id], |r| r.get::<_, String>(0))? {
            work.push(resolve_existing(&row?));
        }
        Ok(BypassCtx { home_real: resolve_existing(&home), home, protected, temps, work })
    }

    /// guard_bypass._target_reason 이 그냥 둘 쓰기 대상인가 (링크를 푼 경로). 설치 경로는 모두 stoner 글자가 들어가 넓게 뺌
    fn writable(&self, p: &str) -> bool {
        !p.contains("stoner")
            && !instruction_like(p)
            && ((self.temps.iter().any(|d| under(p, d)) && !under(p, &self.home_real))
                || self.work.iter().any(|d| under(p, d)))
    }

    /// guard._norm: `~` 를 펴고 cwd 에 붙여 링크를 푼 경로. 못 풀면 None
    fn norm(&self, raw: &str, cwd: &str) -> Option<String> {
        let w = py::expanduser(raw);
        let abs = if w.starts_with('/') { w } else { format!("{cwd}/{w}") };
        realpath(&abs)
    }
}

/// shellscan._EXEC · guard_bypass._STDIN_CODE · _AWK: 셸·인터프리터 (코드를 받아 실행)
fn exec_like(name: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    lazy(
        &RE,
        concat!(
            r"^(?:(?:ba|da|tc|[ckz])?sh|fish|eval|source|ssh|su|watch|xargs|parallel|script|expect|python[\d.]*",
            r"|pypy[\d.]*|node|nodejs|ruby|perl|php|deno|bun|osascript|swift|sqlite3|duckdb|[gnm]?awk|lua|luajit",
            r"|tclsh|Rscript|irb|jshell)$",
        ),
    )
    .is_match(name)
}

// guard_bypass 가 따로 판정하는 명령·래퍼·셸 문법 낱말: 여기서는 판정하지 않고 Python 에 넘김
const BYPASS_PYTHON_ONLY: [&str; 62] = [
    "sudo", "env", "command", "nohup", "nice", "time", "exec", "xargs", "parallel", "timeout", "gtimeout", "stdbuf",
    "caffeinate", "unbuffer", "doas", "sed", "gsed", "perl", "dd", "curl", "wget", "tar", "gtar", "bsdtar", "unzip",
    "gh", "export", "declare", "typeset", "readonly", "local", "printenv", "set", "unset", "security", "aws",
    "kubectl", "op", "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac",
    "function", "select", "coproc", ".", "trap", "alias", "builtin", "enable", "let", "popd", "[[", "noglob",
];
// guard._TERM_INPUT 의 프로그램: 다른 탭에 키를 넣을 수 있음. Top 버튼 승인(run_top_approve)이 켜졌는지는 Python 이 봄
const TERMINALS: [&str; 5] = ["herdr", "cmux", "tmux", "screen", "orca"];
// guard_bypass._ALL_ARGS · _GIT_READ
const ALL_ARGS: [&str; 11] =
    ["rm", "rmdir", "unlink", "shred", "touch", "truncate", "chmod", "chown", "chgrp", "mkdir", "tee"];
const GIT_READ: [&str; 22] = [
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-remote", "blame", "grep", "describe", "merge-base",
    "merge-tree", "cat-file", "fetch", "shortlog", "reflog", "rev-list", "for-each-ref", "show-ref", "name-rev",
    "symbolic-ref", "help",
];

/// 따옴표·연산자만 쓰는 단순 명령 줄의 낱말. 판정을 바꿀 수 있는 셸 문법(변수·치환·glob·괄호·heredoc·백슬래시·
/// 따옴표 밖 줄바꿈 등)이 있으면 None (Python 이 판정)
#[derive(Default)]
struct Simple {
    words: Vec<String>,
    outs: Vec<String>, // > 쓰기 대상
    ins: Vec<String>,  // < 읽기 대상
}

fn simple_commands(command: &str) -> Option<Vec<Simple>> {
    if command.contains(['$', '`', '\\']) || command.chars().any(|c| c.is_control() && c != '\n' && c != '\t') {
        return None;
    }
    let chars: Vec<char> = command.chars().collect();
    let mut out: Vec<Simple> = vec![];
    let mut cur = Simple::default();
    let mut word = String::new();
    let mut in_word = false; // 따옴표만 있는 빈 낱말도 낱말
    let mut pending: Option<bool> = None; // 다음 낱말이 리다이렉션 대상 (true: 쓰기)
    let mut i = 0;
    fn end_word(word: &mut String, in_word: &mut bool, cur: &mut Simple, pending: &mut Option<bool>) {
        if !*in_word {
            return;
        }
        let w = std::mem::take(word);
        match pending.take() {
            Some(true) => cur.outs.push(w),
            Some(false) => cur.ins.push(w),
            None => cur.words.push(w),
        }
        *in_word = false;
    }
    let finish = |cur: &mut Simple, out: &mut Vec<Simple>| -> Option<()> {
        if cur.words.is_empty() {
            return None; // 빈 명령·리다이렉션만 있는 명령
        }
        out.push(std::mem::take(cur));
        Some(())
    };
    while i < chars.len() {
        let c = chars[i];
        match c {
            ' ' | '\t' => end_word(&mut word, &mut in_word, &mut cur, &mut pending),
            '\'' | '"' => {
                let close = chars[i + 1..].iter().position(|&x| x == c)? + i + 1;
                word.extend(&chars[i + 1..close]);
                in_word = true;
                i = close;
            }
            '|' | ';' | '&' => {
                end_word(&mut word, &mut in_word, &mut cur, &mut pending);
                if pending.is_some() {
                    return None;
                }
                let next = chars.get(i + 1).copied();
                if c == '&' && next == Some('>') {
                    pending = Some(true); // &> 파일
                    i += 2;
                    if chars.get(i) == Some(&'>') {
                        i += 1;
                    }
                    continue;
                }
                if (c == '|' && next == Some('&')) || (c == ';' && next == Some(';')) {
                    return None;
                }
                finish(&mut cur, &mut out)?;
                if (c == '|' || c == '&') && next == Some(c) {
                    i += 1;
                }
            }
            '>' | '<' => {
                // 바로 앞이 숫자만인 낱말이면 fd 번호 (2>…)
                if in_word && !word.is_empty() && word.chars().all(|d| d.is_ascii_digit()) && pending.is_none() {
                    word.clear();
                    in_word = false;
                } else {
                    end_word(&mut word, &mut in_word, &mut cur, &mut pending);
                }
                if pending.is_some() {
                    return None;
                }
                let next = chars.get(i + 1).copied();
                if c == '<' {
                    if matches!(next, Some('<' | '(' | '&' | '>')) {
                        return None;
                    }
                    pending = Some(false);
                } else {
                    match next {
                        Some('>') => i += 1,
                        Some('|') | Some('(') => return None,
                        Some('&') => {
                            // >&2 · 2>&1 · >&- : fd 복제, 대상 파일 없음
                            let mut j = i + 2;
                            while chars.get(j).is_some_and(|d| d.is_ascii_digit()) {
                                j += 1;
                            }
                            if chars.get(j) == Some(&'-') {
                                j += 1;
                            }
                            if j == i + 2 || chars.get(j).is_some_and(|d| !matches!(d, ' ' | '\t' | ';' | '|' | '&')) {
                                return None;
                            }
                            i = j;
                            continue;
                        }
                        _ => {}
                    }
                    pending = Some(true);
                }
            }
            '(' | ')' | '{' | '}' | '*' | '?' | '[' | ']' | '!' | '\n' => return None,
            '#' if !in_word => return None,
            '~' if !in_word && !matches!(chars.get(i + 1), None | Some('/' | ' ' | '\t' | ';' | '|' | '&')) => {
                return None; // ~user
            }
            _ => {
                word.push(c);
                in_word = true;
            }
        }
        i += 1;
    }
    end_word(&mut word, &mut in_word, &mut cur, &mut pending);
    if pending.is_some() {
        return None;
    }
    if !cur.words.is_empty() || !cur.outs.is_empty() || !cur.ins.is_empty() {
        finish(&mut cur, &mut out)?;
    }
    if out.is_empty() {
        return None;
    }
    Some(out)
}

/// guard_bypass._positional
fn positional<'a>(args: &'a [String], value_opts: &[&str]) -> Vec<&'a String> {
    let (mut out, mut skip, mut ended) = (vec![], false, false);
    for a in args {
        if skip {
            skip = false;
        } else if ended || !a.starts_with('-') || a == "-" {
            out.push(a);
        } else if a == "--" {
            ended = true;
        } else if value_opts.contains(&a.as_str()) {
            skip = true;
        }
    }
    out
}

/// guard._SECRET_CMD (비밀값을 내보내는 명령) — 규칙을 그대로
fn secret_command(command: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    lazy(
        &RE,
        concat!(
            r"\bsecurity\s+(?:find-(?:generic|internet)-password|dump-keychain|export)\b",
            r"|\bgh\s+auth\s+(?:token|status\b[^\n;|&]*(?:-t\b|--show-token))",
            r"|\baws\s+(?:configure\s+(?:get|export-credentials)|secretsmanager\s+get-secret-value",
            r"|ssm\s+get-parameters?\b[^\n;|&]*--with-decryption|sts\s+get-session-token)",
            r"|\bkubectl\s+(?:get|describe)\s+secrets?\b|\bop\s+(?:read|item\s+get)\b",
            r"|(?:^|[\n;&|(]\s*)(?:printenv|env|export\s+-p|set)\s*(?:$|[\n;&|)])",
            r"|\$\{?\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|CREDENTIAL)\w*",
        ),
    )
    .is_match(command)
}

/// 권한 생략 세션의 Bash 를 guard_bypass.reason(·guard.decide 의 비밀값 판정)이 그냥 둘 것이 확실한가.
/// 단순 명령 줄만 보고, guard_bypass 가 인자를 읽어 판정하는 명령 중 쓰기 대상만 보면 되는 것(rm·mkdir·touch·cp·mv·
/// tee·리다이렉션·cd·git)은 같은 규칙으로 대상을 확인함. 그 밖에 따로 판정하는 명령·셸·인터프리터·래퍼는 넘김
fn bash_bypass_allows(command: &str, payload_cwd: &str, resolved: &[String], ctx: &BypassCtx) -> bool {
    if secret_command(command) || resolved.iter().any(|p| secret_like(p, &ctx.protected)) {
        return false;
    }
    let Some(commands) = simple_commands(command) else {
        return false;
    };
    // 모든 낱말(옵션 값 포함)을 비밀값 이름·보호 폴더로 봄 (Python 은 경로처럼 보이는 낱말만 — 더 넓게 넘김)
    for c in &commands {
        // 이름 자리만이 아니라 모든 낱말: `arch cmux send …` 처럼 앞에 다른 명령이 붙어도 넘김
        if c.words.iter().any(|w| {
            let name = w.rsplit('/').next().unwrap_or(w);
            TERMINALS.iter().any(|t| name.eq_ignore_ascii_case(t))
        }) {
            return false;
        }
        for w in c.words.iter().chain(&c.outs).chain(&c.ins) {
            let value = if w.starts_with('-') { w.split_once('=').map_or(w.as_str(), |x| x.1) } else { w };
            for cand in [w.as_str(), value] {
                let abs = py::expanduser(cand);
                let abs = if abs.starts_with('/') { abs } else { format!("{payload_cwd}/{abs}") };
                if secret_like(&abs, &ctx.protected) {
                    return false;
                }
            }
        }
    }
    let mut cwd = payload_cwd.to_string();
    let target_ok = |raw: &str, cwd: &str| raw.is_empty() || ctx.norm(raw, cwd).is_some_and(|p| ctx.writable(&p));
    for c in &commands {
        if !c.outs.iter().all(|t| target_ok(t, &cwd)) {
            return false;
        }
        let name = c.words[0].as_str();
        let args = &c.words[1..];
        if name.contains('/')
            || name.is_empty()
            || exec_like(name)
            || BYPASS_PYTHON_ONLY.contains(&name)
            || lazy_assign(name)
        {
            return false;
        }
        let targets: Vec<&String> = match name {
            "cd" | "pushd" => {
                let dest = positional(args, &[]);
                cwd = match dest.first() {
                    Some(d) => match ctx.norm(d, &cwd) {
                        Some(p) => p,
                        None => return false,
                    },
                    None => ctx.home.clone(),
                };
                vec![]
            }
            n if ALL_ARGS.contains(&n) => positional(args, &["-m", "--mode"]),
            "mv" | "cp" | "ln" | "install" | "rsync" => {
                // 대상 폴더 옵션 값과 위치 인자 모두 (Python 의 mv 는 위치 인자, cp 류는 대상만 봄 — 더 넓게 확인)
                let mut t: Vec<&String> = args
                    .windows(2)
                    .filter(|w| w[0] == "-t" || w[0] == "--target-directory")
                    .map(|w| &w[1])
                    .collect();
                if args.iter().any(|a| a.starts_with("--target-directory=") || (a.starts_with("-t") && a.len() > 2)) {
                    return false;
                }
                let value_opts: &[&str] = if name == "mv" {
                    &["-t", "--target-directory", "-S", "--suffix"]
                } else {
                    &["-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-e"]
                };
                t.extend(positional(args, value_opts));
                t
            }
            "find" => {
                if args.iter().any(|a| {
                    matches!(a.as_str(), "-delete" | "-exec" | "-execdir" | "-ok" | "-okdir")
                }) {
                    return false;
                }
                vec![]
            }
            "git" => {
                let mut dirs: Vec<&String> = vec![];
                let mut sub: Option<&str> = None;
                let mut k = 0;
                while k < args.len() {
                    let a = args[k].as_str();
                    if a == "-c" || a == "--config-env" || a.starts_with("--config-env=") {
                        return false; // 실행 계열 설정 판정은 Python
                    }
                    if matches!(a, "-C" | "--git-dir" | "--work-tree" | "--namespace" | "--exec-path") {
                        if a == "-C" {
                            match args.get(k + 1) {
                                Some(d) => dirs.push(d),
                                None => return false,
                            }
                        }
                        k += 2;
                    } else if a.starts_with('-') {
                        k += 1;
                    } else {
                        sub = Some(a);
                        break;
                    }
                }
                if matches!(sub, Some("push" | "config")) {
                    return false;
                }
                if sub.is_some_and(|s| GIT_READ.contains(&s)) {
                    vec![]
                } else {
                    dirs
                }
            }
            _ => vec![],
        };
        if !targets.iter().all(|t| target_ok(t, &cwd)) {
            return false;
        }
    }
    true
}

// readonly._check 가 True 일 수 있는 명령 이름 (_PLAIN 과 인자를 보는 명령·cd). 이 밖의 이름은 늘 False
const FAST_READ_HEADS: [&str; 58] = [
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "pwd", "echo", "stat", "du", "df", "readlink",
    "realpath", "basename", "dirname", "nl", "cut", "tr", "column", "cmp", "strings", "md5", "whoami", "id", "uname",
    "which", "true", "sleep", "comm", "rev", "fold", "expand", "od", "hexdump", "lsof", "test", "[", "date", "printf",
    "uniq", "find", "sort", "tree", "file", "shasum", "sha256sum", "md5sum", "rg", "jq", "diff", "sed", "awk", "git",
    "sqlite3", "stoner", "cd",
];
const GIT_SAFE: [&str; 16] = [
    "status", "log", "show", "diff", "rev-parse", "ls-files", "blame", "describe", "shortlog", "cat-file", "branch",
    "remote", "worktree", "reflog", "stash", "merge-tree",
];

/// readonly._stoner
fn stoner_read(args: &[String]) -> bool {
    let a: Vec<&str> = args.iter().map(String::as_str).collect();
    if a.is_empty() || a.contains(&"--") {
        return false;
    }
    if a == ["-h"] || a == ["--help"] || (a.len() == 2 && matches!(a[1], "-h" | "--help") && !a[0].starts_with('-')) {
        return true;
    }
    if matches!(a[0], "query" | "log" | "status" | "who" | "search") {
        return true;
    }
    let rest = &a[1..];
    match a[0] {
        "task" => matches!(rest, [] | ["list"] | ["--json"] | ["list", "--json"] | ["--json", "list"]),
        "tag" | "goal" => rest.is_empty() || (rest.len() == 2 && rest[0] == "show" && !rest[1].starts_with('-')),
        "memo" => {
            let mut it = rest.iter();
            while let Some(option) = it.next() {
                if matches!(*option, "--all" | "--by-kind") {
                    continue;
                }
                if !matches!(*option, "--search" | "--show" | "--ticket" | "--kind")
                    || it.next().is_none_or(|v| v.starts_with('-'))
                {
                    return false;
                }
            }
            true
        }
        _ => a.len() >= 2 && a[0] == "net" && a[1] == "status",
    }
}

/// readonly.git_sub 뒤 하위 명령이 _GIT_SAFE 인지 (아니면 readonly._git 은 False)
fn git_maybe_read(args: &[String]) -> bool {
    let mut i = 0;
    while i < args.len() && args[i].starts_with('-') {
        if args[i] == "-C" && i + 1 < args.len() {
            i += 2;
        } else if args[i] == "--no-pager" || args[i] == "--no-optional-locks" {
            i += 1;
        } else {
            return false;
        }
    }
    i < args.len() && GIT_SAFE.contains(&args[i].as_str())
}

/// readonly.command 가 None 인 것이 확실한가: 단순 명령 줄(simple_commands)로 읽히고, 어느 조각이든 읽기 전용이 될 수
/// 없는 명령(허용 목록 밖 이름·쓰기 하위 명령·/dev/null 밖으로 쓰는 리다이렉트)이면 전체가 None
fn never_fast_read(command: &str) -> bool {
    let Some(commands) = simple_commands(command) else {
        return false;
    };
    commands.iter().any(|c| {
        let name = c.words[0].as_str();
        let args = &c.words[1..];
        if name.contains('/') {
            return false; // 설치된 stoner 실행 파일 경로일 수 있음 (readonly._stoner_bin)
        }
        c.outs.iter().any(|t| t != "/dev/null")
            || (!lazy_assign(name) && !FAST_READ_HEADS.contains(&name))
            || (name == "stoner" && !stoner_read(args))
            || (name == "git" && !git_maybe_read(args))
    })
}

/// 명령 자리의 변수 대입 (`A=1 cmd`) — Python 은 GIT_CONFIG* 대입을 따로 봄
fn lazy_assign(word: &str) -> bool {
    word.split_once('=').is_some_and(|(k, _)| {
        !k.is_empty() && k.chars().next().is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
            && k.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
    })
}

/// 셸 명령에 터미널 프로그램 이름이 있는지 (넓게. 키를 넣는 명령인지는 Python 이 봄). 줄 끝의 \\ 는 셸처럼 이어 붙임, 따옴표·역슬래시는 지움 (guard_typing.mentions 와 같음)
fn names_terminal(payload: &Map<String, Value>) -> bool {
    matches!(payload.get("tool_name").and_then(Value::as_str), Some("Bash" | "Monitor"))
        && payload
            .get("tool_input")
            .and_then(|v| v.get("command"))
            .and_then(Value::as_str)
            .is_some_and(|command| {
                let lower = command.replace("\\\n", "").replace(['\\', '\'', '"'], "").to_lowercase();
                TERMINALS.iter().any(|t| lower.contains(t))
            })
}

/// Top 버튼 승인이 켜져 있는지 (값만 봄. 승인된 값인지는 따지지 않고 넓게)
fn top_button(conn: &rusqlite::Connection) -> R<bool> {
    Ok(db::get_setting(conn, "run_top_approve")?.is_some_and(|v| v.trim().eq_ignore_ascii_case("button")))
}

/// guard_broadkill.mentions 와 같음: 따옴표·역슬래시를 지운 명령 글자로 넓게 고름 (실행되는 자리·대상인지는 Python 이 봄)
fn broad_kill_candidate(payload: &Map<String, Value>) -> bool {
    matches!(payload.get("tool_name").and_then(Value::as_str), Some("Bash" | "Monitor"))
        && payload
            .get("tool_input")
            .and_then(|v| v.get("command"))
            .and_then(Value::as_str)
            .is_some_and(|cmd| {
                let plain = cmd.replace(['\\', '\'', '"'], "");
                let has = |word: &str| plain.contains(word);
                has("pkill") || has("killall") || (has("kill") && (has("pgrep") || has("pidof") || has("-1") || has("-0")))
            })
}

/// scope.candidate 와 같은 조건: Bash 명령에서 'git' 낱말 뒤 어딘가에 'push' 낱말 (넓게 넘기고 판정은 Python)
fn push_candidate(payload: &Map<String, Value>) -> bool {
    if payload.get("tool_name").and_then(Value::as_str) != Some("Bash") {
        return false;
    }
    let Some(cmd) = payload
        .get("tool_input")
        .and_then(|v| v.get("command"))
        .and_then(Value::as_str)
    else {
        return false;
    };
    // 작업 단위 승인 (workapprove.candidate 와 같은 넓이): git … push|tag · gh … merge|release
    word_end(cmd, "git", 0).is_some_and(|end| word_end(cmd, "push", end).is_some() || word_end(cmd, "tag", end).is_some())
        || word_end(cmd, "gh", 0)
            .is_some_and(|end| word_end(cmd, "merge", end).is_some() || word_end(cmd, "release", end).is_some())
}

/// s[from..] 에서 낱말 w 가 처음 나오는 곳의 끝 (앞뒤가 영숫자·밑줄이 아닐 때만)
fn word_end(s: &str, w: &str, from: usize) -> Option<usize> {
    let b = s.as_bytes();
    let word = |c: u8| c.is_ascii_alphanumeric() || c == b'_';
    let mut start = from;
    while let Some(off) = s.get(start..)?.find(w) {
        let (i, j) = (start + off, start + off + w.len());
        if (i == 0 || !word(b[i - 1])) && (j >= b.len() || !word(b[j])) {
            return Some(j);
        }
        start = i + 1;
    }
    None
}

fn log_error(agent: &str, msg: &str) {
    let mut rec = Map::new();
    rec.insert("kind".into(), json!("hook-fail"));
    rec.insert("where".into(), json!("hook-rs"));
    rec.insert("msg".into(), json!(msg.chars().take(500).collect::<String>()));
    incident(rec);
    let path = db::db_path()
        .parent()
        .map(|p| p.join("hook-errors.log"))
        .unwrap_or_else(|| "hook-errors.log".into());
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    // SAFETY: 표준 C 시간 함수에 지역 버퍼만 넘김
    let ts = unsafe {
        let t = libc::time(std::ptr::null_mut());
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut tm);
        let mut buf = [0u8; 32];
        let n = libc::strftime(
            buf.as_mut_ptr().cast(),
            buf.len(),
            c"%Y-%m-%d %H:%M:%S".as_ptr(),
            &tm,
        );
        String::from_utf8_lossy(&buf[..n]).into_owned()
    };
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    {
        let _ = writeln!(f, "--- {ts} {agent} (stoner-hook)\n{msg}");
    }
}

// ---------------------------------------------------------------- 사건 (stoner/incident.py 와 같은 형식)

const INCIDENT_FILE: &str = "incidents.jsonl";
const INCIDENT_MAX_BYTES: u64 = 1024 * 1024;
const SLOW_FLOOR_MS: f64 = 200.0; // 이보다 빠르면 기준값(설정)을 읽지도 않음
const SLOW_DEFAULT_MS: f64 = 800.0; // incident.SETTINGS["incident_slow_hook_ms"]

/// incidents.jsonl 에 한 줄 append (가리기·지문은 Python 이 읽을 때 함). 실패는 무시.
/// incident._append 와 같은 방식: flock 을 잡고 크기를 본 뒤 돌리고, 기다리는 동안 다른 프로세스가 돌렸으면 새로 열어 씀.
/// 한 줄을 write_all 한 번으로 씀 (O_APPEND → 동시에 써도 줄이 섞이지 않음)
fn incident(mut rec: Map<String, Value>) {
    use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
    use std::os::unix::io::AsRawFd;
    let Some(dir) = db::db_path().parent().map(|p| p.to_path_buf()) else {
        return;
    };
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.join(INCIDENT_FILE);
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| (d.as_secs_f64() * 1000.0).round() / 1000.0)
        .unwrap_or(0.0);
    rec.insert("ts".into(), json!(now));
    rec.insert("ver".into(), json!(env!("CARGO_PKG_VERSION")));
    rec.insert("pid".into(), json!(std::process::id()));
    let line = format!("{}\n", Value::Object(rec));
    for _ in 0..3 {
        let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .open(&path)
        else {
            return;
        };
        // SAFETY: 열린 파일의 fd 에 flock 만 부름. 파일을 닫으면 풀림
        if unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX) } != 0 {
            return;
        }
        let (Ok(open_meta), Ok(path_meta)) = (f.metadata(), std::fs::metadata(&path)) else {
            continue;
        };
        if open_meta.ino() != path_meta.ino() {
            continue;
        }
        if open_meta.len() > INCIDENT_MAX_BYTES {
            let _ = std::fs::rename(&path, dir.join(format!("{INCIDENT_FILE}.1")));
            continue;
        }
        let _ = f.write_all(line.as_bytes());
        return;
    }
}

/// 느림 기준 (밀리초): 설정 incident_slow_hook_ms → 기본값. 0 이면 끔
fn slow_limit_ms() -> f64 {
    let path = db::db_path();
    let read = || -> Option<f64> {
        let conn = rusqlite::Connection::open_with_flags(&path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).ok()?;
        conn.busy_timeout(std::time::Duration::from_millis(200)).ok()?;
        let raw: rusqlite::types::Value = conn
            .query_row("SELECT value FROM setting WHERE key = 'incident_slow_hook_ms'", [], |r| r.get(0))
            .optional()
            .ok()??;
        let raw = match raw {
            rusqlite::types::Value::Text(s) => s,
            rusqlite::types::Value::Integer(i) => i.to_string(),
            rusqlite::types::Value::Real(f) => f.to_string(),
            _ => return None,
        };
        if raw.trim().is_empty() {
            return None;
        }
        raw.trim().parse::<f64>().ok().map(|v| v.max(0.0))
    };
    read().unwrap_or(SLOW_DEFAULT_MS)
}

fn check_slow(raw: &[u8], ms: f64) {
    if ms < SLOW_FLOOR_MS {
        return;
    }
    // 이벤트 이름은 느릴 때만 다시 읽음 (평소 경로에서 큰 payload 를 두 번 파싱하지 않게)
    let event = serde_json::from_slice::<Value>(raw)
        .ok()
        .and_then(|v| v.get("hook_event_name").and_then(Value::as_str).map(str::to_owned))
        .unwrap_or_else(|| "?".into());
    let event = event.as_str();
    let limit = slow_limit_ms();
    if limit == 0.0 || ms < limit {
        return;
    }
    let mut rec = Map::new();
    rec.insert("kind".into(), json!("slow"));
    rec.insert("where".into(), json!("hook-rs"));
    rec.insert("ms".into(), json!(ms.round() as i64));
    rec.insert("limit".into(), json!(limit.round() as i64));
    rec.insert("stage".into(), json!(event));
    rec.insert("msg".into(), json!(format!("{event}={}", ms.round() as i64)));
    incident(rec);
}

/// `python -I -m stoner.entry <args>` 에 payload 를 stdin 으로 다시 먹임 (None 이면 stdin 을 그대로 물려줌)
fn to_python(args: &[&str], payload: Option<&[u8]>) {
    let agent = args.last().copied().unwrap_or("");
    let Some(mut cmd) = python::command(&[&["-m", "stoner.entry"], args].concat()) else {
        log_error(
            agent,
            "Python 을 못 찾음 (stoner setup 다시 실행, 또는 STONER_PYTHON 지정) → 기록 못 함",
        );
        if agent != "codex" && payload.is_some_and(is_pre_tool_use) {
            answer_unjudged(NO_PYTHON);
        }
        return;
    };
    cmd.stdin(if payload.is_some() {
        Stdio::piped()
    } else {
        Stdio::inherit()
    });
    // PreToolUse 판정(codex 는 메일만)은 hook timeout 전에 끝나야 함: 자식 출력을 받아 두고, 입력 쓰기·출력 읽기·대기가
    // 어디서 멈추든 감시 시계(start_watchdog)가 마감에 자식 프로세스 그룹을 정리하고 무응답으로 끝냄
    let watched = agent != "codex" && payload.is_some_and(is_pre_tool_use);
    if !watched {
        match cmd.spawn() {
            Ok(mut child) => {
                if let (Some(mut stdin), Some(data)) = (child.stdin.take(), payload) {
                    let _ = stdin.write_all(data);
                }
                let _ = child.wait();
            }
            Err(e) => log_error(agent, &format!("Python 실행 실패: {e}")),
        }
        return;
    }
    {
        use std::os::unix::process::CommandExt;
        cmd.stdout(Stdio::piped()).process_group(0); // 손자까지 한 번에 끝낼 수 있게 자기 그룹으로
    }
    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(e) => {
            log_error(agent, &format!("Python 실행 실패: {e}"));
            use std::io::ErrorKind::{NotFound, PermissionDenied};
            // 파일이 없거나 실행 권한이 없는 것은 설치 문제, 나머지는 프로세스·메모리 부족
            let install = matches!(e.kind(), NotFound | PermissionDenied);
            answer_unjudged(if install { NO_PYTHON } else { BUSY });
            return;
        }
    };
    CHILD_GROUP.store(child.id() as i32, std::sync::atomic::Ordering::SeqCst);
    if let (Some(mut stdin), Some(data)) = (child.stdin.take(), payload) {
        let data = data.to_vec(); // 자식이 안 읽어 파이프가 차도 막히지 않게 따로 씀
        let writer = std::thread::Builder::new().spawn(move || {
            let _ = stdin.write_all(&data);
        });
        if let Err(e) = writer {
            // 입력을 못 넘겼으므로 자식은 빈 입력으로 끝남 → 그 답을 쓰지 않음
            log_error(agent, &format!("스레드를 띄우지 못함: {e}"));
            let _ = child.kill();
            let _ = child.wait();
            answer_unjudged(BUSY);
            return;
        }
    }
    let mut out = Vec::new();
    if let Some(mut stdout) = child.stdout.take() {
        let _ = stdout.read_to_end(&mut out);
    }
    let status = child.wait();
    let ok = status.as_ref().is_ok_and(|status| status.success());
    match delegated_decision(&out, ok) {
        Ok(relay) => answer(relay),
        Err(why) => {
            log_error(agent, why);
            use std::os::unix::process::ExitStatusExt;
            let killed = status.is_ok_and(|status| status.signal().is_some()); // 메모리 부족 등으로 강제 종료됨
            // 출력 없이 스스로 비정상 종료: hook 코드는 오류에도 0 으로 끝나므로 그 전에(모듈 불러오기) 실패한 것
            let silent = !ok && out.iter().all(u8::is_ascii_whitespace);
            answer_unjudged(if killed {
                BUSY
            } else if silent {
                NO_PYTHON
            } else {
                FAILED
            });
        }
    }
}

/// 판정을 받지 못했을 때의 답: 권한 생략 세션이면 거부, 아니면 무응답 (= Claude Code 평소 권한 판정).
/// why 는 안내 문구 (BUSY·FAILED·NO_PYTHON)
fn answer_unjudged(why: &'static str) {
    let bypass = WATCH.load(std::sync::atomic::Ordering::SeqCst) == WATCHED_BYPASS;
    let deny = bypass.then(|| refusal(why));
    answer(deny.as_deref().map(str::as_bytes));
}

/// 위임한 Python 판정 출력을 검증 (#157 재리뷰): 정상 종료의 무응답은 그대로 무응답(허용), 정상 종료의 출력은 JSON
/// 객체(permissionDecision 이 있으면 allow·deny·ask)일 때만 전달. 비정상 종료는 deny 만 전달하고 나머지는 판정 실패
fn delegated_decision(out: &[u8], ok: bool) -> Result<Option<&[u8]>, &'static str> {
    if out.iter().all(u8::is_ascii_whitespace) {
        return if ok { Ok(None) } else { Err("Python 판정이 출력 없이 비정상 종료") };
    }
    let Ok(v) = serde_json::from_slice::<Value>(out) else {
        return Err("Python 판정 출력이 JSON 이 아님");
    };
    // 내용이 있으면 guard 가 내는 PreToolUse 판정 모양이어야 함: 이벤트 이름과 결정 값이 모두 맞아야 전달 (#157 3차 리뷰)
    let spec = v.get("hookSpecificOutput");
    if spec.and_then(|h| h.get("hookEventName")).and_then(Value::as_str) != Some("PreToolUse") {
        return Err("Python 판정 출력에 PreToolUse 이벤트 이름이 없음");
    }
    let decision = spec.and_then(|h| h.get("permissionDecision")).and_then(Value::as_str);
    match (ok, decision) {
        (true, Some("allow" | "deny" | "ask")) | (false, Some("deny")) => Ok(Some(out)),
        (true, _) => Err("Python 판정 출력의 permissionDecision 이 없거나 올바르지 않음"),
        (false, _) => Err("Python 판정이 비정상 종료"),
    }
}

/// 판정 답을 한 번만 냄 (감시 시계의 확인과 겹치지 않게). 출력 없음(허용)도 답한 것으로 침.
/// 잠금이 아니라 한 번 바꾸는 표시라, 결과 쓰기가 막혀도 감시 시계는 기다리지 않음 (#157 재리뷰)
static ANSWERED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
/// 위임한 Python 자식의 프로세스 그룹 (0 = 없음)
static CHILD_GROUP: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(0);
/// 감시할 호출인지: 0 = 아직 모름(입력을 다 못 읽음), WATCHED = PreToolUse(codex 제외), UNWATCHED = 감시 안 함,
/// WATCHED_BYPASS = 권한 생략(bypassPermissions) 세션의 PreToolUse
const WATCHED: u8 = 1;
const UNWATCHED: u8 = 2;
const WATCHED_BYPASS: u8 = 3;
static WATCH: std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(0);

/// answer 가 답을 다 씀 (감시 시계가 쓰는 도중에 끝내지 않게)
static WRITTEN: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

fn claim_answer() -> bool {
    use std::sync::atomic::Ordering::SeqCst;
    ANSWERED.compare_exchange(false, true, SeqCst, SeqCst).is_ok()
}

/// 감시 시계가 마감에 이르렀음 (응답권을 잡기 전에 켬): 그 뒤로 프로세스 종료는 감시 시계가 맡음 (#158 리뷰)
static DEADLINE_FIRED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// 감시 시계가 마감에 이르렀으면 이 스레드는 끝내지 않고 기다림 — 감시 시계가 _exit 함
fn yield_to_watchdog() {
    if DEADLINE_FIRED.load(std::sync::atomic::Ordering::SeqCst) {
        loop {
            std::thread::park();
        }
    }
}

fn answer(out: Option<&[u8]>) {
    if !claim_answer() {
        // 응답권은 main 이 한 번만 찾으므로, 잃었다면 감시 시계가 잡은 것: 감시 시계가 끝낼 때까지 기다림
        loop {
            std::thread::park();
        }
    }
    if let Some(out) = out.filter(|o| !o.is_empty()) {
        let mut stdout = std::io::stdout();
        let _ = stdout.write_all(out);
        if !out.ends_with(b"\n") {
            let _ = stdout.write_all(b"\n");
        }
        let _ = stdout.flush();
    }
    WRITTEN.store(true, std::sync::atomic::Ordering::SeqCst);
}

/// hook 전체 감시 시계: 마감 기점은 hook 프로세스 시작(main 첫 줄)이고, 입력 읽기부터 판정·위임·출력까지 덮음.
/// HOOK_DEADLINE 에 감시 안 할 호출(PreToolUse 아님)로 밝혀졌으면 그냥 끝나고, 아니면(입력을 아직 다 못 읽은 경우 포함)
/// ① 응답권을 잡고 ② 위임한 자식 그룹을 끝내고 ③ 바로 끝냄 (무응답 = Claude Code 평소 권한 판정). 권한 생략 세션은 무응답이 곧
/// 실행이라 끝내기 전에 거부를 씀. stoner 가드 확인창(마감 확인)은 0.2.9 에서 뺌
fn start_watchdog() {
    // 스레드를 못 띄우면 감시 없이 판정함 (여기서 panic 하면 답 없이 끝남)
    let _ = std::thread::Builder::new().spawn(|| {
        use std::sync::atomic::Ordering::SeqCst;
        if let Some(left) = HOOK_DEADLINE.checked_sub(elapsed()) {
            std::thread::sleep(left);
        }
        if WATCH.load(SeqCst) == UNWATCHED {
            return;
        }
        // 응답권을 먼저 잡고 나서 그룹을 끝냄: 그룹 종료로 풀려난 위임 경로가 다른 답(무응답·위임 실패)을 먼저 내지 못하게
        // (#157 3차 리뷰). 이미 다른 경로가 답했으면 그 답을 둠
        DEADLINE_FIRED.store(true, SeqCst);
        let mine = claim_answer();
        let group = CHILD_GROUP.load(SeqCst);
        if group > 0 {
            // SAFETY: 음수 pid 는 그 프로세스 그룹 전체에 신호 — 위임할 때 만든 자식 전용 그룹
            unsafe {
                libc::kill(-group, libc::SIGKILL);
            }
        }
        if mine && WATCH.load(SeqCst) == WATCHED_BYPASS {
            let out = format!("{}\n", refusal(BUSY));
            // 출력이 처음부터 막혀 있을 수도 있으니 쓰기는 따로 하고 잠깐만 기다림 (끝나든 말든 그다음 종료)
            let (done, wait) = std::sync::mpsc::channel();
            // SAFETY: fd 1 에 직접 씀 — 다른 스레드가 쥔 std stdout 잠금을 거치지 않음
            let write = |out: &str| unsafe {
                libc::write(1, out.as_ptr().cast(), out.len());
            };
            let copy = out.clone();
            let writer = std::thread::Builder::new().spawn(move || {
                write(&copy);
                log_error("claude", UNJUDGED);
                let _ = done.send(());
            });
            match writer {
                Ok(_) => {
                    let _ = wait.recv_timeout(ANSWER_WRITE_WAIT);
                }
                Err(_) => write(&out), // 스레드를 못 띄움: 막힐 수 있어도 직접 씀
            }
        } else if !mine {
            // 마감 직전에 답한 경로가 아직 쓰는 중일 수 있음: 판정이 잘리지 않게 잠깐 기다림
            let end = elapsed() + ANSWER_WRITE_WAIT;
            while !WRITTEN.load(SeqCst) && elapsed() < end {
                std::thread::sleep(std::time::Duration::from_millis(5));
            }
        }
        // SAFETY: 종료 처리(stdout flush 등)를 건너뛰고 바로 끝냄 — 막힌 쓰기를 기다리지 않게
        unsafe { libc::_exit(0) }
    });
}

/// 거부 이유 (shared/strings.json): 시간·자원 부족이라 다시 하면 될 일 / 판정 중 오류 / Python 이 실행되지 않음(설치·업그레이드 중)
const BUSY: &str = "guard.unchecked";
const FAILED: &str = "guard.failed";
const NO_PYTHON: &str = "guard.no_python";

/// 사건 기록용 (stoner doctor 에서 횟수를 봄)
const UNJUDGED: &str = "제한 시간 안에 판정하지 못해 거부함 (권한 확인 생략 세션)";

/// 권한 생략 세션의 호출을 판정하지 못했을 때의 거부 (guard.refusal 과 같은 문구).
/// 언어 설정은 다른 스레드에서 잠깐만 기다려 읽음: DB 가 막혀서 여기 왔을 수 있음
fn refusal(why: &str) -> String {
    let (tx, rx) = std::sync::mpsc::channel();
    let _ = std::thread::Builder::new().spawn(move || {
        let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE | rusqlite::OpenFlags::SQLITE_OPEN_NO_MUTEX;
        let conn = rusqlite::Connection::open_with_flags(db::db_path(), flags).ok();
        if let Some(conn) = &conn {
            let _ = conn.busy_timeout(LANG_WAIT / 2);
        }
        let _ = tx.send(text::is_en(conn.as_ref()));
    });
    let en = rx.recv_timeout(LANG_WAIT).unwrap_or(false);
    json!({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": text::text(why, en, &[]),
    }})
    .to_string()
}

fn is_pre_tool_use(payload: &[u8]) -> bool {
    watch_kind(payload) != UNWATCHED
}

/// serde 가 못 읽는 입력(깊은 중첩·짝 없는 surrogate — Python 은 읽음)에서 권한 생략 세션의 PreToolUse 인지만 글자로 봄
/// (hook.py _skimmed 와 같음)
fn skim_bypass(payload: &[u8]) -> bool {
    let text = String::from_utf8_lossy(payload);
    [r#""hook_event_name"\s*:\s*"PreToolUse""#, r#""permission_mode"\s*:\s*"bypassPermissions""#]
        .iter()
        .all(|p| Regex::new(p).is_ok_and(|re| re.is_match(&text)))
}

fn watch_kind(payload: &[u8]) -> u8 {
    let Ok(v) = serde_json::from_slice::<Value>(payload) else {
        return if skim_bypass(payload) { WATCHED_BYPASS } else { UNWATCHED };
    };
    if v.get("hook_event_name").and_then(Value::as_str) != Some("PreToolUse") {
        return UNWATCHED;
    }
    if v.get("permission_mode").and_then(Value::as_str) == Some("bypassPermissions") {
        WATCHED_BYPASS
    } else {
        WATCHED
    }
}

fn main() {
    STARTED.get_or_init(std::time::Instant::now);
    let args: Vec<String> = std::env::args().skip(1).collect();
    let agent = match args.as_slice() {
        [a] if AGENTS.contains(&a.as_str()) => a.as_str(),
        _ => {
            // 인자가 예상과 다르면 Python CLI 가 같은 인자로 오류를 냄
            let rest: Vec<&str> = args.iter().map(String::as_str).collect();
            to_python(&[&["hook"], rest.as_slice()].concat(), None);
            exit(0);
        }
    };
    if db::env_nonempty("STONER_NO_RECORD").is_some() {
        exit(0);
    }
    if agent != "codex" {
        start_watchdog(); // 입력 읽기 전부터: 호출자가 입력을 늦게 닫아도 마감은 hook 시작 기준
    }
    let mut raw = Vec::new();
    let _ = std::io::stdin().read_to_end(&mut raw);
    let watch = if agent == "codex" { UNWATCHED } else { watch_kind(&raw) };
    WATCH.store(watch, std::sync::atomic::Ordering::SeqCst);
    let started = std::time::Instant::now();
    let result = std::panic::catch_unwind(|| run(agent, &raw));
    let ms = started.elapsed().as_secs_f64() * 1000.0;
    let own = matches!(result, Ok(Ok(_)));
    match result {
        Ok(Ok(out)) => answer(out.as_deref().map(str::as_bytes)),
        Ok(Err(Fail::Delegate)) | Err(_) => to_python(&["hook", agent], Some(&raw)),
        Ok(Err(Fail::Log(msg))) => {
            log_error(agent, &msg);
            // DB 잠금을 끝까지 기다리다 판정하지 못함: 무응답 (stoner 가드 확인창은 0.2.9 에서 뺌), 권한 생략 세션은 거부
            answer_unjudged(BUSY);
        }
    }
    if own {
        // 답을 먼저 내고 잼. Python 으로 넘긴 경우는 Python hook 이 따로 잼
        check_slow(&raw, ms);
    }
    yield_to_watchdog(); // 마감에 이르렀으면 종료는 감시 시계가
    exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_notice_reads_decimal_time() {
        // 0.2.33 까지 updates.py 가 소수로 저장한 시각도 Python 에 넘기지 않고 읽음 (#463)
        let mut conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT);
             INSERT INTO setting VALUES ('update_behind', '3'), ('update_notified_at', '1000000.811501');",
        )
        .unwrap();
        let tx = conn.transaction().unwrap();
        assert!(matches!(update_notice(&tx, 1_000_000.0 + 3600.0), Ok(None)));
        assert!(matches!(update_notice(&tx, 1_000_002.5 + 86400.0), Ok(Some(_))));
        let saved = db::get_setting(&tx, "update_notified_at").ok().flatten();
        assert_eq!(saved.as_deref(), Some("1086402"));
    }

    #[test]
    fn path_words_cover_python_words() {
        let words =
            path_words(r#"ls && cat "a b/c.db" | head; echo $(cat ../x/db) `cat y/z` --out=o/p -q ~ x"#).unwrap();
        for w in ["a b/c.db", "../x/db", "y/z", "o/p", "~"] {
            assert!(words.iter().any(|x| x == w), "{w} not in {words:?}");
        }
        assert!(!words.iter().any(|x| x == "x" || x == "-q" || x == "ls"));
        // 줄 이음은 이어 붙인 낱말도, ANSI-C·로캘 따옴표는 풀지 않고 넘김, 낱말이 너무 많아도 넘김
        let joined = path_words("cat ../h/a\\\npp/db \"x/\\\ny\"").unwrap();
        assert!(joined.iter().any(|x| x == "../h/app/db") && joined.iter().any(|x| x == "x/y"), "{joined:?}");
        assert_eq!(path_words("cat $'../h/app/db'"), None);
        assert_eq!(path_words("cat ../h/$\"app\"/db"), None);
        let many: String = (0..=MAX_PATH_WORDS).map(|i| format!("d/{i} ")).collect();
        assert_eq!(path_words(&many), None);
        assert!(path_words(&"d/same ".repeat(MAX_PATH_WORDS + 5)).is_some());
    }

    #[test]
    fn bare_words_cover_python_bare_words() {
        // guard._bare_words: `/`·`.`·`~` 없는 낱말, 옵션 값, `-` 로 시작하는 것까지 (cwd 에 있는지는 부르는 쪽이 봄)
        let (paths, bare, globs) =
            command_words("ls && cat rl | head; echo $(cat chain1) --file=lnk -- -x 'q w' a/b r* --o=n?.t -[x]").unwrap();
        for w in ["r*", "n?.t", "-[x]"] {
            assert!(globs.iter().any(|x| x == w), "{w} not in {globs:?}");
        }
        for w in ["rl", "chain1", "lnk", "-x", "q w", "ls", "cat"] {
            assert!(bare.iter().any(|x| x == w), "{w} not in {bare:?}");
        }
        assert!(!bare.iter().any(|x| x == "a/b") && paths.iter().any(|x| x == "a/b"));
        let many: String = (0..=MAX_BARE_WORDS).map(|i| format!("w{i} ")).collect();
        assert_eq!(command_words(&many), None);
        assert!(command_words(&"same ".repeat(MAX_BARE_WORDS + 5)).is_some());
        assert_eq!(MAX_BARE_WORDS, 5_000); // guard.MAX_BARE_WORDS 와 같게
    }

    #[test]
    fn fnmatch_like_python() {
        // fnmatch.translate: `*`·`?`·`[…]`·`[!…]`, 닫히지 않은 `[` 는 글자, `^` 는 부정 아님
        let m = |p: &str, n: &str| fnmatch_regex(p).unwrap().is_match(n);
        assert!(m("r*", "rl") && m("r?", "rl") && m("[r]l", "rl") && m("[!x]l", "rl") && m("no*s.txt", "notes.txt"));
        assert!(!m("r?", "rll") && !m("[!r]l", "rl") && !m("R*", "rl") && m("*", "a\nb"));
        assert!(m("a[", "a[") && m("[^r]l", "^l") && !m("[^r]l", "xl") && m("[a-c]x", "bx") && m("[]]", "]"));
        assert!(m("*.tx[t]", "x.txt") && m("a.b", "a.b") && !m("a.b", "axb"));
    }

    #[test]
    fn bash_brackets_become_fnmatch_like_python() {
        // guard._bash_glob: 대괄호 맨 앞 `^` → `!`, `[:…:]`·`[=…=]`·`[.….]` 가 든 묶음은 통째로 `?`
        for (p, want) in [
            ("[^x]l", "[!x]l"),
            ("[[:alpha:]]l", "?l"),
            ("r[[:alpha:]]", "r?"),
            ("[![:digit:]]l", "?l"),
            ("[[=r=]]l", "?l"),
            ("[[.r.]]l", "?l"),
            ("[]^]x", "[]^]x"),
            ("[!^]x", "[!^]x"),
            ("a[", "a["),
            ("*.t[x]t", "*.t[x]t"),
        ] {
            assert_eq!(bash_glob(p), want, "{p}");
        }
        let many: String = (0..=MAX_GLOB_WORDS).map(|i| format!("a[{i}] ")).collect();
        assert_eq!(command_words(&many), None);
        assert!(command_words(&"a[0] ".repeat(MAX_GLOB_WORDS + 5)).is_some());
        assert_eq!(MAX_GLOB_WORDS, 1_000); // guard.MAX_GLOB_WORDS 와 같게
    }

    #[test]
    fn glob_expands_like_python() {
        let tmp = std::env::temp_dir().join(format!("hook-glob-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(tmp.join("w")).unwrap();
        std::fs::create_dir_all(tmp.join("h/app/data")).unwrap();
        for f in ["w/rl", "w/README", "w/.hid", "h/app/data/db.sqlite"] {
            std::fs::write(tmp.join(f), "x").unwrap();
        }
        let cwd = format!("{}/w", tmp.to_string_lossy());
        let w = || Walk::new(MAX_GLOB_DIRS, MAX_GLOB_VISITS);
        let got = |p: &str| {
            let mut v: Vec<String> = glob_expand(p, &cwd, 100, &mut Listing::new(), &mut w()).unwrap();
            v.sort();
            v
        };
        assert_eq!(got("r*"), vec![format!("{cwd}/rl")]);
        assert_eq!(got("*"), vec![format!("{cwd}/README"), format!("{cwd}/rl")]); // 숨김 파일은 `.` 으로 시작할 때만
        assert_eq!(got(".h*"), vec![format!("{cwd}/.hid")]);
        assert_eq!(got("../h/ap*/d?ta/db.*"), vec![format!("{cwd}/../h/app/data/db.sqlite")]);
        assert!(got("zz*").is_empty());
        assert_eq!(glob_expand("*", &cwd, 1, &mut Listing::new(), &mut w()), None); // 상한을 넘으면 None (Python 에 넘김)
        // 폴더 목록은 한 번만 읽음: 읽은 뒤 생긴 파일은 같은 listing 으로는 안 보임
        let mut listing = Listing::new();
        assert_eq!(glob_expand("n*", &cwd, 100, &mut listing, &mut w()), Some(vec![]));
        std::fs::write(tmp.join("w/new"), "x").unwrap();
        assert_eq!(glob_expand("n*", &cwd, 100, &mut listing, &mut w()), Some(vec![]));
        assert_eq!(glob_expand("n*", &cwd, 100, &mut Listing::new(), &mut w()), Some(vec![format!("{cwd}/new")]));
        // zsh `**`·`***` 조각은 여러 단계 (0단계 포함, 숨김 폴더는 안 들어감). 훑는 폴더가 cap 을 넘으면 None
        std::fs::create_dir_all(tmp.join("w/s/deep")).unwrap();
        std::fs::create_dir_all(tmp.join("w/.git/x")).unwrap();
        std::fs::write(tmp.join("w/s/deep/y"), "x").unwrap();
        std::fs::write(tmp.join("w/.git/x/y"), "x").unwrap();
        assert_eq!(got("**/y"), vec![format!("{cwd}/s/deep/y")]);
        assert_eq!(got("***/y"), vec![format!("{cwd}/s/deep/y")]);
        assert_eq!(got("s/**/y"), vec![format!("{cwd}/s/deep/y")]);
        assert_eq!(got("**/rl"), vec![format!("{cwd}/rl")]);
        // 마지막 조각 `**` 는 아래 폴더들과 `*` 에 맞는 것 모두
        assert!(got("**").contains(&format!("{cwd}/s/deep")) && got("**").contains(&format!("{cwd}/rl")));
        assert_eq!(glob_expand("**/z", &cwd, 100, &mut Listing::new(), &mut Walk::new(1, MAX_GLOB_VISITS)), None);
        std::fs::remove_dir_all(&tmp).unwrap();
    }

    #[test]
    fn zsh_only_syntax_is_handed_to_python() {
        // guard._zsh_words 가 넓게 펼치는 모양: 묶음 고르기·숫자 범위·대괄호 안 `[.`·`[=` → Rust 는 풀지 않고 넘김
        for c in ["cat (r|x)l", "cat r<->", "cat r<1-20>", "cat<r<->", "cat [r[:alpha:][.x.]l", "cat [r[=x=]l",
                  "cat (x)l", "cat ../h/(app|x)/db"] {
            assert!(zsh_only(c), "{c}");
        }
        // `$(…)` 는 명령 치환이라 glob 묶음이 아님
        for c in ["cat r*", "cat **/y", "cat [[:alpha:]]l", "ls | head", "(cd x && ls)", "echo a<b", "cat <in >out",
                  "echo $(pwd)", "echo $(ls|head)"] {
            assert!(!zsh_only(c), "{c}");
        }
        // heredoc 이 아닌 `<<`(산술·따옴표·주석) 뒤 줄도 봄, 끝 표시가 없는 heredoc 은 빼지 않음 (#150 리뷰)
        for c in ["echo $((1<<2))\ncat (r|x)l", "echo '<<A'\ncat (r|x)l", ": # <<A\ncat r<->", "echo \"a<<B\"\ncat (r|x)l",
                  "(( y = 1<<3 ))\ncat r<->", "cat <<EOF\nno end\ncat (r|x)l", "cat <<EOF\nx\nEOF\ncat (r|x)l"] {
            assert!(zsh_only(c), "{c:?}");
        }
        for c in ["cat > o.py <<'EOF'\nprint(x) if (a|b) else f(y)\nEOF", "cat <<-\"END\" > o\n\tsee (r|x)l\n\tEND",
                  "cat <<\\E\n(r|x)l\nE"] {
            assert!(!zsh_only(c), "{c:?}");
        }
        // 명령 안에서 glob 옵션을 바꾸면 넘김 (guard._glob_options)
        for c in ["setopt globdots; cat **/h", "unsetopt caseglob; cat R*", "emulate ksh; cat x", "shopt -s extglob",
                  "set -o kshglob", "setopt EXTENDED_GLOB\ncat r#l",
                  // #150 재리뷰: `set -4`(GLOB_DOTS)·`options[…]=`·셸을 옵션과 함께 부름
                  "set -4; cat */x/h", "set -e4; cat x", "setopt -4", "options[extendedglob]=on",
                  "zsh -o extendedglob -c 'cat ^zz'", "zsh --extendedglob -c x", "zsh -4 -c x", "zsh +o caseglob -c x",
                  "bash -O extglob -c 'cat +(r)l'", "sh -o glob_subst -c y", "/bin/zsh -o extendedglob -c x",
                  // #153 리뷰: 따옴표·`\` 로 쓴 이름, 옵션 인자에 변수·치환
                  "setopt extended\\_glob", "setopt extended''glob", "s\\etopt extendedglob", "\"zsh\" -o extendedglob -c x",
                  "z\\sh -o extendedglob -c x", "setopt ${o}glob", "setopt $o", "setopt `echo x`", "shopt -s $o",
                  "set -o $o", "set -$f", "emulate $m", "options[$o]=on", "zsh -o $o -c x", "zsh --$o -c x",
                  "bash -O \"$o\" -c x", "zsh -o pipefail -o $o -c x", "bash --norc -O $o -c x", "zsh -eo $o -c x",
                  // #155 리뷰 ①: 줄 이음은 글자 없이 이어 붙임
                  "setopt extended\\\nglob", "setopt extended\\\n_glob", "set\\\nopt extendedglob"] {
            assert!(glob_options(c), "{c:?}");
        }
        for c in ["cat setopt.txt", "git status", "echo emulated", "set -e; cat x", "set -euo pipefail", "zsh -c 'ls'",
                  "bash script.sh", "cat zsh-o.txt", "echo -4", "zsh -o errexit -c x", "bash --norc -c 'ls'",
                  "set -- $x", "set -e; echo $x", "zsh -c \"$cmd\"", "echo \"set\" done", "set -x; echo `date`",
                  // #155 리뷰 ②: `-c` 문자열 안의 `-o $x` 는 셸 옵션이 아님
                  "bash -c \"curl -o $out https://example.com\"", "zsh -c \"gcc -o $out main.c\"",
                  "xargs -I{} sh -c 'ls {} -o $x'", "bash -lc \"cd $dir && ls -o $x\"", "bash --norc -c 'ls -o $x'"] {
            assert!(!glob_options(c), "{c:?}");
        }
        // #155 후속: 옵션 값 가운데의 변수
        for c in ["zsh -o extended$g -c x", "set -o extended$g", "zsh --extended$g -c x", "bash -O ext$g -c x"] {
            assert!(glob_options(c), "{c:?}");
        }
        for c in ["zsh -o pipefail -c 'curl -o x$y'", "bash -c 'ls -o x$y'"] {
            assert!(!glob_options(c), "{c:?}");
        }
    }

    #[test]
    fn dynamic_commands_and_inline_code_are_handed_to_python() {
        for c in ["c=rm; $c -rf x", "\"$c\" -rf x", "${c}r config set x 1", "ls | $c", "$(echo rm) -rf x",
                  "`echo rm` -rf x", "x=1 $c y", "sudo $c x", "if true; then $c; fi", "echo $($c x)"] {
            assert!(dynamic_command(c), "{c:?}");
        }
        for c in ["echo $HOME", "cat $f", "for f in *.md; do wc -l $f; done", "x=$(ls); echo $x", "git status"] {
            assert!(!dynamic_command(c), "{c:?}");
        }
        for c in ["python3 -c 'print(1)'", "python3 -Ic x", "uv run python -c x", ".venv/bin/python3 -c x",
                  "node -e x", "node --eval x", "node -p x", "ruby -e x", "perl -lne x", "perl -E x", "php -r x",
                  "deno eval x", "\"python3\" -c x", "echo $(python3 -c x)",
                  // #163 리뷰 ③: 셸이 벗기는 따옴표·`\` 로 쓴 이름도 (정규화한 뒤 찾음)
                  "py''thon3 -c x", "p\\ython3 -c x", "\"pyth\"on3 -c x", "no''de -e x", "pe\\rl -e x"] {
            assert!(inline_code(c), "{c:?}");
        }
        for c in ["python3 -m pytest -q", "python3 script.py", "node app.js", "git status", "echo python"] {
            assert!(!inline_code(c), "{c:?}");
        }
    }

    #[test]
    fn huge_commands_are_handed_to_python() {
        // guard.MAX_COMMAND_WORDS·MAX_COMMAND_BYTES (heredoc 본문 뺌): 넘으면 분석하지 않고 넘김 → Python 이 바로 확인
        assert_eq!((MAX_COMMAND_WORDS, MAX_COMMAND_BYTES), (10_000, 200_000));
        let many: String = (0..=MAX_COMMAND_WORDS).map(|i| format!("d/{i} ")).collect();
        assert!(too_large(&format!("cat {many}")));
        assert!(too_large(&format!("echo {}", "x".repeat(MAX_COMMAND_BYTES + 1))));
        assert!(!too_large(&format!("cat > o <<'EOF'\n{}\nEOF", "w x/y ".repeat(MAX_COMMAND_WORDS))));
        assert!(!too_large("cat a b c"));
        // 판정 하나의 hook 전체 마감 (넘긴 Python 을 기다리는 한도 포함): hook timeout 5초 안
        assert!(HOOK_DEADLINE + LANG_WAIT + ANSWER_WRITE_WAIT < std::time::Duration::from_secs(5));
        assert!(OWN_WORK_LIMIT < HOOK_DEADLINE);
    }

    #[test]
    fn nested_shell_strings_are_handed_to_python() {
        // 셸 문자열 안 명령은 Python 이 셸 명령으로 다시 판정 (guard._nested_scripts) → Rust 는 넘김
        for c in ["bash -c 'cat x'", "sh -c \"cat x\"", "/bin/zsh -c 'ls'", "ksh -c x", "dash -c x", "bash -lc 'ls'",
                  "bash --norc -o pipefail -c 'ls'", "env X=1 bash -c ls", "\"bash\" -c ls", "b\\ash -c ls",
                  "find . -exec sh -c 'ls' \\;", "eval 'cat x'", "eval cat x", "echo `eval x`", "echo $(eval x)",
                  "(sh -c ls)", "ls && eval x", "bash -c $'cat \\x41'",
                  // #156 리뷰: 값을 받는 옵션 뒤 `-c`, 표준 입력·`<(…)` 로 셸에 넣기
                  "bash --rcfile /dev/null -c x", "echo x | sh", "echo x |bash -s", "cat a | /bin/zsh", "bash <<< x",
                  "<<< x bash", "sh -s <<<x", "source <(echo x)", ". <(echo x)", "bash <(echo x)", "bash < <(echo x)"] {
            assert!(nested_shell(c), "{c:?}");
        }
        for c in ["cat bash.txt", "git status", "ls -c", "echo evaluate", "bash script.sh", "zsh", "grep -n sh x",
                  "cat medieval.txt", "echo hi | grep sh", "cat <<< x", "diff <(ls a) <(ls b)", "ls | shuf"] {
            assert!(!nested_shell(c), "{c:?}");
        }
    }

    #[test]
    fn recursive_globs_share_one_walk_and_budget() {
        let tmp = std::env::temp_dir().join(format!("hook-walk-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        for i in 0..10 {
            std::fs::create_dir_all(tmp.join(format!("w/t/d{i}"))).unwrap();
        }
        let cwd = [format!("{}/w", tmp.to_string_lossy())];
        let mut walk = Walk::new(100, 1_000);
        assert_eq!(walk.subdirs(&cwd, false).map(|v| v.len()), Some(12)); // w, t, d0..d9
        let reads = walk.reads;
        assert_eq!(walk.subdirs(&cwd, false).map(|v| v.len()), Some(12));
        assert_eq!(walk.reads, reads, "같은 트리를 다시 훑음");
        // 상한은 명령 전체에 한 번: 읽기(새로 읽은 폴더)는 한 번만 빼고, 본 폴더 합은 visits 에서 뺌 (#150 재리뷰)
        let mut reads_only = Walk::new(12, 1_000);
        for _ in 0..10 {
            assert!(reads_only.subdirs(&cwd, false).is_some());
        }
        assert_eq!(Walk::new(11, 1_000).subdirs(&cwd, false), None); // 읽은 폴더 12 > 11
        let mut small = Walk::new(100, 30);
        assert!(small.subdirs(&cwd, false).is_some() && small.subdirs(&cwd, false).is_some());
        assert_eq!(small.subdirs(&cwd, false), None); // 낱말 셋이 함께 본 폴더 36 > 30
        // 판정 전체 마감 시간 (guard.MAX_GUARD_SECONDS 와 같게): 지나면 None → Python 에 넘김 (#156 리뷰)
        assert_eq!(MAX_GUARD_SECS, 3);
        let mut late = Walk::new(100, 1_000);
        late.deadline = std::time::Instant::now();
        assert_eq!(late.subdirs(&cwd, false), None);
        assert_eq!(glob_expand("w*", &tmp.to_string_lossy(), 100, &mut Listing::new(), &mut late), None);
        std::fs::remove_dir_all(&tmp).unwrap();
    }

    #[test]
    fn realpath_follows_links_like_python() {
        let tmp = std::env::temp_dir().join(format!("hook-realpath-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(tmp.join("a/data")).unwrap();
        std::os::unix::fs::symlink("a/data", tmp.join("ln")).unwrap();
        std::os::unix::fs::symlink(tmp.join("loop"), tmp.join("loop")).unwrap();
        let root = realpath(&tmp.to_string_lossy()).unwrap();
        let t = tmp.to_string_lossy();
        assert_eq!(realpath(&format!("{t}/ln/db")), Some(format!("{root}/a/data/db")));
        assert_eq!(realpath(&format!("{t}/a/../ln/./x/../db")), Some(format!("{root}/a/data/db")));
        assert_eq!(realpath(&format!("{t}/missing/../a")), Some(format!("{root}/a")));
        assert_eq!(realpath(&format!("{t}/loop/x")), None);
        std::fs::remove_dir_all(&tmp).unwrap();
    }
}
