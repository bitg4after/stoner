//! stoner-wait <agent> — `stoner hook-wait <agent>`(adapters.hook_wait_main·wait_and_wake) 의 Rust 구현.
//! Claude Stop hook(asyncRewake)으로 떠서 최대 7일 머무는 프로세스라 메모리를 적게 쓰는 게 목적.
//! 종료 코드: 2 = 깨울 메시지를 stderr 에 출력함(세션을 깨움), 0 = 그 밖의 모든 경우.
//! DB 없음·스키마 버전 다름·예상 밖 인자는 시작할 때 Python 으로 넘기고 그 종료 코드를 그대로 씀.
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use serde_json::Value;
use std::io::{Read, Write};
use std::process::{exit, Stdio};
use std::time::Duration;
use stoner_native::{db, mailbox, python, text, Delegate};

const AGENTS: [&str; 3] = ["claude", "codex", "gemini"];
/// hook timeout(설치값)보다 먼저 스스로 끝내기 위한 여유 (adapters.WAIT_MARGIN_SEC)
const WAIT_MARGIN_SEC: f64 = 60.0;
const POLL_SEC: f64 = 3.0;
const DISPATCHER_POLL_SEC: f64 = 0.3; // adapters.DISPATCHER_POLL_SEC
/// hooks_install.WAIT_TIMEOUT 과 같음
const DEFAULT_TIMEOUT_SEC: i64 = 7 * 86400;

/// int(s) 중 흔한 모양만 (앞뒤 공백·부호·숫자 사이 _). 그 밖은 None → Python 이 같은 오류를 냄
fn py_int(s: &str) -> Option<i64> {
    let t = stoner_native::py::strip(s);
    let digits = t.strip_prefix(['+', '-']).unwrap_or(t);
    if digits.is_empty()
        || digits.starts_with('_')
        || digits.ends_with('_')
        || digits.contains("__")
    {
        return None;
    }
    t.replace('_', "").parse().ok()
}

/// 넘긴 Python 의 종료 코드. Python 을 못 찾거나 못 띄우면 0 (세션을 깨우지 않음)
fn to_python(args: &[&str], payload: Option<&[u8]>) -> i32 {
    let Some(mut cmd) = python::command(&[&["-m", "stoner.entry", "hook-wait"], args].concat())
    else {
        return 0;
    };
    cmd.stdin(if payload.is_some() {
        Stdio::piped()
    } else {
        Stdio::inherit()
    });
    let Ok(mut child) = cmd.spawn() else { return 0 };
    if let (Some(mut stdin), Some(data)) = (child.stdin.take(), payload) {
        let _ = stdin.write_all(data);
    }
    child.wait().ok().and_then(|s| s.code()).unwrap_or(0)
}

fn wait_and_wake(
    conn: &Connection,
    session_id: &str,
    timeout_sec: i64,
    poll: f64,
) -> Result<i32, Delegate> {
    let token = stoner_native::token_hex4();
    let deadline = stoner_native::now() + (timeout_sec as f64 - WAIT_MARGIN_SEC).max(0.0);
    // waiter_until: 대기자가 끝나는 시각. 프로세스가 강제로 죽어 정리를 못 해도 만료를 알 수 있게
    conn.execute(
        "UPDATE agent_session SET waiter_token = ?, waiter_until = ? WHERE session_id = ?",
        params![token, deadline, session_id],
    )?;
    let result = poll_mail(conn, session_id, &token, deadline, poll);
    // 시간이 다 돼 끝나도 자기 표시를 지움. 안 지우면 아무도 안 깨우는데 "대기 중" 으로 보임
    let _ = conn.execute(
        "UPDATE agent_session SET waiter_token = NULL, waiter_until = NULL \
         WHERE session_id = ? AND waiter_token = ?",
        params![session_id, token],
    );
    result
}

// adapters._batch_delay: one urgent message flushes the batch. Only the current role holder waits.
fn batch_delay(
    conn: &Connection,
    session_id: &str,
    pending: &[mailbox::Message],
    now: f64,
    deadline: f64,
) -> Result<f64, Delegate> {
    if pending.is_empty() || pending.len() >= 5 {
        return Ok(0.0);
    }
    let mut until = deadline;
    let mut query = conn.prepare_cached("SELECT batch_until FROM message WHERE id = ?")?;
    for message in pending {
        let Some(at) = query
            .query_row([&message.id], |row| row.get::<_, Option<f64>>(0))
            .optional()?
            .flatten()
        else {
            return Ok(0.0);
        };
        if at <= now || at >= deadline {
            return Ok(0.0);
        }
        until = until.min(at);
    }
    if is_dispatcher(conn, session_id)? {
        return Ok(until - now);
    }
    Ok(0.0)
}

fn is_dispatcher(conn: &Connection, session_id: &str) -> Result<bool, Delegate> {
    let role: Option<String> = conn
        .query_row(
            "SELECT session_id FROM session_role WHERE role = 'dispatcher'",
            [],
            |row| row.get(0),
        )
        .optional()?;
    Ok(match role {
        Some(sid) => db::resolve_session(conn, &sid)? == session_id,
        None => false,
    })
}

// adapters._seen: (changes when another connection commits, last message row)
fn seen(conn: &Connection) -> Result<(i64, i64), Delegate> {
    let version = conn
        .prepare_cached("PRAGMA data_version")?
        .query_row([], |row| row.get(0))?;
    let last = conn
        .prepare_cached("SELECT COALESCE(max(rowid), 0) FROM message")?
        .query_row([], |row| row.get(0))?;
    Ok((version, last))
}

// adapters._nap: the dispatcher rests less when a message arrived that may be its own.
// Without `mail` it waits for the end of the turn, so any change counts.
fn nap(
    conn: &Connection,
    session_id: &str,
    poll: f64,
    mut before: (i64, i64),
    mail: bool,
) -> Result<(), Delegate> {
    if !is_dispatcher(conn, session_id)? {
        std::thread::sleep(Duration::from_secs_f64(poll));
        return Ok(());
    }
    let end = std::time::Instant::now() + Duration::from_secs_f64(poll);
    loop {
        let left = end.saturating_duration_since(std::time::Instant::now());
        if left.is_zero() {
            return Ok(());
        }
        std::thread::sleep(left.min(Duration::from_secs_f64(DISPATCHER_POLL_SEC)));
        let now = seen(conn)?;
        if now.0 != before.0
            && (!mail
                || now.1 != before.1
                    && conn
                        .prepare_cached(
                            "SELECT 1 FROM message WHERE rowid > ? AND to_type <> 'channel' \
                             AND NOT (to_type = 'session' AND to_value <> ?) LIMIT 1",
                        )?
                        .exists(params![before.1, session_id])?)
        {
            return Ok(());
        }
        before = now;
    }
}

fn poll_mail(
    conn: &Connection,
    session_id: &str,
    token: &str,
    deadline: f64,
    poll: f64,
) -> Result<i32, Delegate> {
    let waiter = |conn: &Connection| {
        conn.query_row(
            "SELECT waiter_token, claude_stop_pending FROM agent_session WHERE session_id = ?",
            [session_id],
            |r| Ok((r.get::<_, Option<String>>(0)?, r.get::<_, bool>(1)?)),
        )
        .optional()
    };
    while stoner_native::now() < deadline {
        let before = seen(conn)?; // before the check, so that a commit during it is seen
        let (current, stopped) = waiter(conn)?.unwrap_or_default();
        if current.as_deref() != Some(token) {
            return Ok(0);
        }
        // The parallel Stop hook has not necessarily committed the turn boundary yet.
        if !stopped {
            nap(conn, session_id, poll, before, false)?;
            continue;
        }
        let now = stoner_native::now();
        let pending: Vec<_> = mailbox::pending_for(conn, session_id, now)?
            .into_iter()
            .filter(mailbox::wake_eligible)
            .collect();
        let delay = batch_delay(conn, session_id, &pending, now, deadline)?;
        if delay > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(poll.min(delay)));
            continue;
        }
        if !pending.is_empty() {
            let tx = Transaction::new_unchecked(conn, TransactionBehavior::Immediate)?;
            let (current, stopped) = waiter(&tx)?.unwrap_or_default();
            if current.as_deref() != Some(token) {
                return Ok(0);
            }
            if !stopped {
                continue;
            }
            let now = stoner_native::now();
            let pending: Vec<_> = mailbox::pending_for(&tx, session_id, now)?
                .into_iter()
                .filter(mailbox::wake_eligible)
                .collect();
            if pending.is_empty() || batch_delay(&tx, session_id, &pending, now, deadline)? > 0.0 {
                continue;
            }
            // Python renders the current role/goal policy. Release the write lock first and
            // keep the same token so a prompt or newer Stop wins during process startup.
            if pending.iter().any(|m| m.kind == "handoff")
                && mailbox::needs_policy(&tx, session_id)?
            {
                tx.rollback()?;
                let input =
                    serde_json::json!({"session_id": session_id, "_stoner_waiter_token": token});
                return Ok(to_python(&["claude"], Some(input.to_string().as_bytes())));
            }
            let request = match pending.as_slice() {
                [message] if message.kind == "handoff" => Some(&message.id),
                _ => None,
            };
            mailbox::mark_delivered(&tx, &pending, session_id, "claude-rewake", now)?;
            tx.execute(
                "UPDATE agent_session SET waiter_token = NULL, waiter_until = NULL, \
                 choice_turn_request = ?, claude_stop_pending = 0 WHERE session_id = ?",
                params![request, session_id],
            )?;
            // 전달 기록과 같은 트랜잭션에서 만듦 (만들다 실패해 Python 에 넘겨도 전달 안 된 채로 남게)
            let out = mailbox::render(&tx, &pending, text::is_en(Some(conn)))?;
            tx.commit()?;
            eprintln!("{out}");
            // Best-effort observation after delivery is committed, as in adapters.wait_and_wake.
            let kind = "health.v1.wake_attempt";
            let id = format!("claude-rewake:{session_id}:{}", pending[0].id);
            let payload = serde_json::json!({
                "id": id, "session": session_id, "adapter": "claude", "engine": "claude",
                "transport": ["claude-rewake"], "outcome": "delivered", "reason": null,
            });
            let _ = conn.execute(
                "INSERT INTO event_log (ts, kind, summary, payload, source)
                 SELECT ?1, ?2, ?2, ?3, 'wait' WHERE NOT EXISTS
                 (SELECT 1 FROM event_log WHERE kind = ?2 AND ts >= ?4 AND json_extract(payload, '$.id') = ?5)",
                params![now, kind, payload.to_string(), now - 7.0 * 86400.0, id],
            );
            return Ok(2);
        }
        nap(conn, session_id, poll, before, true)?;
    }
    Ok(0)
}

fn main() {
    // 예상 못 한 panic 도 세션을 깨우지 않게 0 (Python 은 모든 예외를 0 으로 삼킴)
    std::panic::set_hook(Box::new(|_| exit(0)));
    let args: Vec<String> = std::env::args().skip(1).collect();
    let rest: Vec<&str> = args.iter().map(String::as_str).collect();
    let agent = match rest.as_slice() {
        [a] if AGENTS.contains(a) => *a,
        _ => exit(to_python(&rest, None)),
    };
    let timeout = match std::env::var("STONER_WAIT_TIMEOUT") {
        Ok(v) => py_int(&v),
        Err(_) => Some(DEFAULT_TIMEOUT_SEC),
    };
    let Some(timeout) = timeout else {
        exit(to_python(&rest, None))
    };
    if agent != "claude" {
        exit(0);
    }
    let mut raw = Vec::new();
    if std::io::stdin().read_to_end(&mut raw).is_err() {
        exit(0);
    }
    let Ok(text) = std::str::from_utf8(&raw) else {
        exit(0)
    };
    let Ok(Value::Object(payload)) =
        serde_json::from_str::<Value>(if text.is_empty() { "{}" } else { text })
    else {
        exit(0)
    };
    let session_id = match payload.get("session_id") {
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        Some(v) if stoner_native::py::truthy(v) => exit(to_python(&rest, Some(&raw))),
        _ => exit(0),
    };
    let conn = match db::open() {
        Ok(c) => c,
        Err(_) => exit(to_python(&rest, Some(&raw))),
    };
    // STONER_WAIT_POLL 은 시험용 (Python 은 3초 고정)
    let poll = db::env_nonempty("STONER_WAIT_POLL")
        .and_then(|v| v.parse().ok())
        .unwrap_or(POLL_SEC);
    exit(wait_and_wake(&conn, &session_id, timeout, poll).unwrap_or(0));
}
