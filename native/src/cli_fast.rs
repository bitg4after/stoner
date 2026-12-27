//! Narrow CLI entry points for common records. Delegate before any committed change if a case needs Python.
use crate::{db, delegate, memo, py, text, Delegate};
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use std::io::IsTerminal;

type Result<T> = std::result::Result<T, Delegate>;

fn exists(conn: &Connection, sql: &str, params: impl rusqlite::Params) -> Result<bool> {
    Ok(conn
        .query_row(sql, params, |_| Ok(()))
        .optional()?
        .is_some())
}

pub fn memos(conn: &Connection, now: f64, en: bool) -> Result<String> {
    if std::io::stdout().is_terminal() {
        return delegate("terminal memo wrapping");
    }
    let mut statement = conn.prepare(&format!(
        "SELECT {} FROM memo WHERE done_at IS NULL ORDER BY done_at IS NOT NULL, created_at DESC LIMIT 100",
        memo::MEMO_COLUMNS
    ))?;
    let root = db::work_root();
    let mut lines = Vec::new();
    for row in statement.query_map([], memo::memo_row)? {
        let row = row?;
        if row.special {
            return delegate("special memo formatting");
        }
        lines.push(memo::cli_line(&row, now, &root, en));
    }
    if lines.is_empty() {
        return Ok(if en { "no memos\n" } else { "메모 없음\n" }.into());
    }
    Ok(lines.join("\n") + "\n")
}

pub fn memo_add(
    conn: &Connection,
    title: &str,
    body: &str,
    author: Option<String>,
    now: f64,
    en: bool,
) -> Result<String> {
    if author.is_none()
        && std::io::stdin().is_terminal()
        && std::io::stdout().is_terminal()
        && std::io::stderr().is_terminal()
    {
        return delegate("human terminal memo provenance");
    }
    save_memo(
        conn,
        MemoInput {
            title,
            body,
            author,
            ticket: None,
            root: &db::work_root(),
        },
        now,
        en,
    )
}

pub struct MemoInput<'a> {
    pub title: &'a str,
    pub body: &'a str,
    pub author: Option<String>,
    pub ticket: Option<&'a str>,
    pub root: &'a str,
}

pub fn save_memo(conn: &Connection, input: MemoInput<'_>, now: f64, en: bool) -> Result<String> {
    let MemoInput {
        title,
        body,
        author,
        ticket,
        root,
    } = input;
    let title_text = py::strip(title);
    if py::splitlines(title) != [title] || title_text.is_empty() || memo::tagged(title_text) {
        return delegate("memo title validation or special kind");
    }
    let cwd = std::env::current_dir().map_err(|e| Delegate(e.to_string()))?;
    let Some(cwd) = cwd.to_str() else {
        return delegate("non-UTF-8 worktree path");
    };
    let body = py::strip(body);
    let content = if body.is_empty() {
        title_text.into()
    } else {
        format!("{title_text}\n{body}")
    };
    let tx = Transaction::new_unchecked(conn, TransactionBehavior::Immediate)?;
    let (unit, path) = memo::unit_for(&tx, cwd)?;
    tx.execute(
        "INSERT INTO memo (body,author,work_unit_id,worktree_path,created_at,for_user)
                VALUES (?,?,?,?,?,0)",
        params![
            content,
            author,
            ticket.filter(|value| !value.is_empty()).or(unit.as_deref()),
            path,
            now
        ],
    )?;
    let id = tx.last_insert_rowid();
    // reminders.kick ignores a new memo with no human origin or reminder link.
    // If legacy orphan rows already refer to the new ID, let Python decide before commit.
    if db::get_setting(&tx, "reminders_enabled")?.as_deref() == Some("1")
        && exists(
            &tx,
            "SELECT 1 FROM reminder_link WHERE memo_id=?1
                       UNION ALL SELECT 1 FROM inbound WHERE memo_id=?1 LIMIT 1",
            [id],
        )?
    {
        return delegate("reminder provenance or existing link");
    }
    let saved = memo::memo_get(&tx, id)?.ok_or_else(|| Delegate("inserted memo missing".into()))?;
    let output = memo::cli_line(&saved, now, root, en) + "\n";
    tx.commit()?;
    Ok(output)
}

pub fn ack(
    conn: &Connection,
    id: &str,
    session: &str,
    state: &str,
    now: f64,
    en: bool,
) -> Result<String> {
    let tx = Transaction::new_unchecked(conn, TransactionBehavior::Immediate)?;
    if exists(&tx, "SELECT 1 FROM inbound WHERE message_id=?1
                    UNION ALL SELECT 1 FROM message WHERE id=?1 AND sender LIKE 'external:%' LIMIT 1", [id])? {
        return delegate("channel task effects");
    }
    ack_task(&tx, id, session, state, now)?;
    let previous: Option<String> = tx
        .query_row(
            "SELECT state FROM message WHERE id=? AND kind='handoff'",
            [id],
            |r| r.get(0),
        )
        .optional()?;
    tx.execute(
        "UPDATE delivery SET acked_at=? WHERE message_id=? AND session_id=?",
        params![now, id, session],
    )?;
    if let Some(previous) = previous {
        tx.execute(
            "UPDATE message SET state=?,state_ack_at=? WHERE id=? AND kind='handoff'",
            params![state, now, id],
        )?;
        if previous == "submitted" && state == "accepted" {
            let kind = "health.v1.first_acceptance";
            let payload = serde_json::json!({"id":id}).to_string();
            tx.execute("INSERT INTO event_log (ts,kind,summary,payload,source)
                        SELECT ?1,?2,?2,?3,'health' WHERE NOT EXISTS
                        (SELECT 1 FROM event_log WHERE kind=?2 AND ts>=?4 AND json_extract(payload,'$.id')=?5)",
                       params![now,kind,payload,now-7.0*86400.0,id])?;
        }
    }
    let output = format!("{} → {state}\n", text::text("mcp.acked", en, &[("id", id)]));
    tx.commit()?;
    Ok(output)
}

/// Only the current, consistently linked active assignment is handled here. Other shapes
/// go through Python so refusal evidence, legacy recovery, and reopen epochs are preserved.
fn ack_task(tx: &Connection, id: &str, session: &str, state: &str, now: f64) -> Result<()> {
    let mut query = tx.prepare(
        "SELECT t.id,t.owner,m.to_value,m.to_type,m.kind FROM task t
         LEFT JOIN message m ON m.id=t.handoff_id WHERE t.handoff_id=? LIMIT 2",
    )?;
    let tasks = query
        .query_map([id], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, Option<String>>(1)?,
                r.get::<_, Option<String>>(2)?,
                r.get::<_, Option<String>>(3)?,
                r.get::<_, Option<String>>(4)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let [(task, Some(owner), Some(recipient), Some(to_type), Some(kind))] = tasks.as_slice() else {
        if !tasks.is_empty() || exists(tx, "SELECT 1 FROM assignment WHERE handoff_id=?", [id])? {
            return delegate("ambiguous, superseded or malformed task link");
        }
        return Ok(());
    };
    let caller = db::resolve_session(tx, session)?;
    if to_type != "session"
        || kind != "handoff"
        || db::resolve_session(tx, recipient)? != caller
        || db::resolve_session(tx, owner)? != caller
    {
        return delegate("assignment recipient or owner differs");
    }

    let latest = tx.query_row(
        "SELECT epoch,session_id,handoff_id,ended_at,lease_until_active_tick,lease_paused_at,reason
         FROM assignment WHERE task_id=? ORDER BY epoch DESC LIMIT 1", [task], |r| Ok((
            r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,Option<String>>(2)?,r.get::<_,Option<f64>>(3)?,
            r.get::<_,Option<f64>>(4)?,r.get::<_,Option<f64>>(5)?,r.get::<_,Option<String>>(6)?,
    ))).optional()?;
    let Some((epoch, holder, Some(handoff), None, until, paused, reason)) = latest else {
        return delegate("legacy or ended assignment");
    };
    if handoff != id
        || db::resolve_session(tx, &holder)? != caller
        || reason.as_deref() == Some("superseded")
    {
        return delegate("stale assignment or epoch");
    }
    let lease = db::get_setting(tx, "assignment_lease_sec")?
        .and_then(|lease| lease.trim().parse::<f64>().ok())
        .unwrap_or(7200.0)
        .max(0.0);
    let clock = tx
        .query_row("SELECT active FROM active_clock WHERE id=1", [], |r| {
            r.get::<_, f64>(0)
        })
        .optional()?
        .unwrap_or(0.0);
    let expired = lease > 0.0 && until.is_some_and(|expiry| expiry <= clock);
    if expired && !matches!(state, "completed" | "failed") {
        return delegate("expired lease refusal");
    }
    if lease > 0.0 && until.is_some() && !expired {
        tx.execute(
            "UPDATE assignment SET lease_until_active_tick=? WHERE task_id=? AND epoch=?",
            params![clock + lease, task, epoch],
        )?;
    }
    let task_state = match state {
        "accepted" | "working" => "working",
        "completed" => "done",
        "failed" => "failed",
        "declined" => "declined",
        _ => return delegate("unknown task state"),
    };
    let done_at = (task_state != "working").then_some(now);
    tx.execute(
        "UPDATE task SET state=?,done_at=?,updated_at=? WHERE id=?",
        params![task_state, done_at, now, task],
    )?;
    if let Some(ended) = done_at {
        tx.execute(
            "UPDATE assignment SET ended_at=?,reason=? WHERE task_id=? AND ended_at IS NULL",
            params![ended, task_state, task],
        )?;
    } else if paused.is_some() {
        let next = (lease > 0.0).then_some(clock + lease);
        tx.execute("UPDATE assignment SET lease_until_active_tick=?,lease_paused_at=NULL WHERE task_id=? AND epoch=?",
                   params![next,task,epoch])?;
        // Match assignment.pause_lease: the first deadline after a long wait can wake once.
        let key = format!("{task}:{epoch}");
        tx.execute(
            "DELETE FROM watchdog WHERE kind='lease-resume' AND ref=?",
            [&key],
        )?;
        tx.execute(
            "INSERT OR REPLACE INTO watchdog (kind,ref,since,attempt_at) VALUES ('lease-released',?,?,?)",
            params![key, now, next],
        )?;
    }
    Ok(())
}

pub fn status_board(conn: &Connection, now: f64, en: bool) -> Result<String> {
    let tx = conn.unchecked_transaction()?;
    if exists(&tx, "SELECT 1 FROM assignment WHERE ended_at IS NULL
        UNION ALL SELECT 1 FROM remote_ask WHERE state='sent' AND kind='permission'
        UNION ALL SELECT 1 FROM setting WHERE key GLOB 'approval_inbox_*' AND value='ledger'
        UNION ALL SELECT 1 FROM setting WHERE key='board_backlog_order' LIMIT 1", [])? {
        return delegate("live approvals, pending memos, assignments, or an order of the backlog");
    }
    let mut memos = tx.prepare("SELECT kind,body FROM memo WHERE done_at IS NULL")?;
    for row in memos.query_map([], |row| {
        Ok((row.get::<_, Option<String>>(0)?, row.get::<_, String>(1)?))
    })? {
        let (kind, body) = row?;
        let pending = match kind.as_deref().filter(|kind| !kind.is_empty()) {
            Some(kind) => kind == "pending",
            None => {
                py::strip(&body).starts_with("[PENDING]") || py::strip(&body).starts_with("[대기]")
            }
        };
        if pending {
            return delegate("pending memo summary");
        }
    }
    let (mut open, mut done) = (Vec::new(), Vec::new());
    let mut query = tx.prepare(
        "SELECT id,title,state,updated_at,done_at,next_step,note,owner,handoff_id,source_id
         FROM task WHERE state IN ('working','review','waiting-user','waiting-session') OR done_at>=?
         ORDER BY updated_at DESC,id DESC")?;
    let stale = db::get_setting(&tx, "task_stale_min")?
        .and_then(|v| v.trim().parse::<f64>().ok())
        .unwrap_or(30.0)
        .max(1.0)
        * 60.0;
    let rows = query.query_map([now - 86400.0], |r| {
        Ok((
            r.get::<_, i64>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, f64>(3)?,
            r.get::<_, Option<f64>>(4)?,
            r.get::<_, Option<String>>(5)?,
            r.get::<_, Option<String>>(6)?,
            r.get::<_, Option<String>>(7)?,
            r.get::<_, Option<String>>(8)?,
            r.get::<_, Option<String>>(9)?,
        ))
    })?;
    for row in rows {
        let (id, title, state, updated, finished, next, note, owner, handoff, source) = row?;
        if owner.is_some()
            || handoff.is_some()
            || source.is_some()
            || state == "waiting-user"
            || (now - updated >= stale
                && matches!(state.as_str(), "working" | "review" | "waiting-session"))
            || exists(
                &tx,
                "SELECT 1 FROM task_tag WHERE task_id=? AND removed_at IS NULL",
                [id],
            )?
        {
            return delegate("task board row needs full classification");
        }
        match state.as_str() {
            "working" | "review" | "waiting-session" => {
                let age = text::ago(Some(updated), now, en);
                let mut line = format!("  #{id} {title} · {age}");
                if let Some(step) = next.as_deref().filter(|s| !s.is_empty()) {
                    line.push_str(&format!(" · {} {step}", if en { "next:" } else { "다음:" }));
                } else if let Some(note) = note.as_deref().and_then(|v| {
                    py::splitlines(v)
                        .into_iter()
                        .map(py::strip)
                        .find(|v| !v.is_empty())
                }) {
                    let note = if note.chars().count() > 80 {
                        note.chars().take(79).collect::<String>() + "…"
                    } else {
                        note.into()
                    };
                    line.push_str(&format!(
                        " · {} {note}",
                        if en { "reply:" } else { "회신:" }
                    ));
                }
                open.push((state, line));
            }
            "done" | "failed" | "declined" => {
                let mark = match state.as_str() {
                    "done" => "✓",
                    "failed" => "✗",
                    _ => "–",
                };
                if done.len() < 5 {
                    done.push(format!(
                        "  {mark} #{id} {title} · {}",
                        text::ago(finished, now, en)
                    ));
                }
            }
            _ => return delegate("task board unknown state"),
        }
    }
    if open.is_empty() && done.is_empty() {
        return Ok(if en {
            "no open requests\n"
        } else {
            "요청 할 일 없음\n"
        }
        .into());
    }
    let (n, d) = (open.len(), done.len());
    let mut lines = vec![if en {
        format!("{n} requests open · {d} recently finished")
    } else {
        format!("요청 할 일 {n}건 진행 중 · 최근 완료 {d}건")
    }];
    for (state, ko, english) in [
        ("working", "진행 중", "running"),
        ("review", "리뷰", "review"),
        ("waiting-session", "다른 세션 대기", "waiting for session"),
    ] {
        let group = open
            .iter()
            .filter(|(key, _)| key == state)
            .map(|(_, line)| line)
            .collect::<Vec<_>>();
        if !group.is_empty() {
            lines.push(format!(
                "[{}] {}",
                if en { english } else { ko },
                group.len()
            ));
            lines.extend(group.into_iter().cloned());
        }
    }
    if !done.is_empty() {
        lines.push(if en {
            "[recently finished]".into()
        } else {
            "[최근 완료]".into()
        });
        lines.extend(done);
    }
    Ok(lines.join("\n") + "\n")
}

pub fn send(
    conn: &Connection,
    body: &str,
    to: &str,
    sender: &str,
    now: f64,
    en: bool,
) -> Result<String> {
    if [
        "CLAUDE_CODE_SESSION_ID",
        "STONER_LAUNCH_ID",
        "CODEX_THREAD_ID",
    ]
    .into_iter()
    .any(|key| db::env_nonempty(key).is_some())
    {
        return delegate("sender or launch identity");
    }
    if sender == "stoner" || sender.starts_with("external:") {
        return delegate("reserved sender");
    }
    let (kind, target) = if to == "broadcast" {
        ("broadcast", None)
    } else if let Some(session) = to.strip_prefix("session:").filter(|s| !s.is_empty()) {
        ("session", Some(session))
    } else {
        match to
            .strip_prefix("channel:")
            .filter(|channel| !channel.is_empty())
        {
            Some(channel) => ("channel", Some(channel)),
            None => return delegate("other address routing"),
        }
    };
    let tx = Transaction::new_unchecked(conn, TransactionBehavior::Immediate)?;
    if exists(
        &tx,
        "SELECT 1 FROM session_guard WHERE session_id=?1
        UNION ALL SELECT 1 FROM guard_pending WHERE at>=?2
        UNION ALL SELECT 1 FROM engine_receipt
        UNION ALL SELECT 1 FROM engine_route
        UNION ALL SELECT 1 FROM engine_event LIMIT 1",
        params![sender, now - 10.0],
    )? {
        return delegate("guarded send or engine delivery recovery");
    }
    let pids = {
        let mut query=tx.prepare("SELECT pid FROM agent_session WHERE ended_at IS NULL AND agent!='claude' AND pid IS NOT NULL")?;
        let found = query.query_map([], |r| r.get::<_, i64>(0))?;
        found.collect::<rusqlite::Result<Vec<_>>>()?
    };
    if pids.into_iter().any(|pid| db::alive(Some(pid))) {
        return delegate("non-Claude wake delivery");
    }
    let warn = db::get_setting(&tx, "message_warn_chars")?.unwrap_or_else(|| "600".into());
    if !warn.is_empty()
        && !warn
            .trim()
            .parse::<usize>()
            .is_ok_and(|limit| limit == 0 || body.chars().count() <= limit)
    {
        return delegate("message length warning");
    }
    let target = if kind == "channel" {
        target.map(str::to_owned)
    } else if let Some(session) = target {
        if !db::session_exists(&tx, session)? {
            return delegate("session prefix or unknown recipient");
        }
        Some(db::resolve_session(&tx, session)?)
    } else {
        None
    };
    let dispatcher = tx
        .query_row(
            "SELECT session_id FROM session_role WHERE role='dispatcher'",
            [],
            |r| r.get::<_, String>(0),
        )
        .optional()?
        .map(|sid| db::resolve_session(&tx, &sid))
        .transpose()?
        .filter(|sid| !sid.is_empty());
    let mut notice = None;
    let mut payload = body.to_owned();
    let mut kind = kind;
    let mut target = target;
    if let Some(dispatcher) = dispatcher.as_deref() {
        let from = db::resolve_session(&tx, sender)?;
        if db::session_exists(&tx, sender)?
            && from != dispatcher
            && !(kind == "session"
                && target
                    .as_deref()
                    .is_some_and(|target| target == dispatcher || target == sender))
            && db::get_setting(&tx, "route_via_dispatcher")?.as_deref() != Some("off")
        {
            let address = target
                .as_ref()
                .map_or_else(|| kind.to_owned(), |target| format!("{kind}:{target}"));
            let head = if en {
                format!("[relay request → {address}]")
            } else {
                format!("[경유 요청 → {address}]")
            };
            notice = Some(if en {
                format!("via dispatcher: {address} → role:dispatcher (the dispatcher summarizes and forwards)")
            } else {
                format!("dispatcher 경유: {address} → role:dispatcher (중계가 요약해 전달)")
            });
            payload = format!("{head}\n{body}");
            kind = "session";
            target = Some(dispatcher.into());
        }
    }
    if kind == "channel" {
        return delegate("direct external channel delivery");
    }
    let priority = if kind == "session"
        && target
            .as_deref()
            .is_some_and(|v| Some(v) == dispatcher.as_deref())
    {
        "wake"
    } else {
        "normal"
    };
    let id = crate::token_hex4();
    let body: String = payload.chars().take(4000).collect();
    tx.execute(
        "INSERT INTO message (id,kind,sender,to_type,to_value,body,refs,priority,state,created_at,expires_at)
         VALUES (?,'event',?,?,?,?,'[]',?,'open',?,?)",
        params![id,sender,kind,target,body,priority,now,now+3.0*86400.0],
    )?;
    tx.execute(
        "INSERT INTO message_unverified_sender (message_id) VALUES (?)",
        [&id],
    )?;
    tx.commit()?;
    if let Some(notice) = notice {
        use std::io::Write;
        // Output failure cannot retry the committed send.
        let _ = writeln!(std::io::stderr(), "{notice}");
    }
    Ok(id + "\n")
}
