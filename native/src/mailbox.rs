//! mailbox.py 의 수신 판정·전달 기록·render 와 hook._may_have_mail. 규격: docs/spec/message-v1.md
use crate::{py, text, Delegate};
use regex::Regex;
use rusqlite::{params, params_from_iter, Connection, OptionalExtension};
use serde_json::Value;
use std::collections::BTreeSet;
use std::sync::OnceLock;

pub fn choice_lines(conn: &Connection, id: &str, en: bool) -> rusqlite::Result<Vec<String>> {
    let raw = conn
        .query_row("SELECT reply_choices FROM message WHERE id = ?", params![id], |r| {
            r.get::<_, Option<String>>(0)
        })
        .optional()?
        .flatten();
    let value = raw.and_then(|raw| serde_json::from_str::<Value>(&raw).ok());
    let Some((question, options)) = value
        .as_ref()
        .and_then(|v| v["question"].as_str().zip(v["options"].as_array()))
    else {
        return Ok(Vec::new());
    };
    let mut lines = vec![
        "    ".to_string(),
        format!("    {}", text::text("mailbox.choices_heading", en, &[])),
        format!("    {question}"),
    ];
    for (i, option) in options.iter().enumerate() {
        let Some(label) = option["label"].as_str() else {
            return Ok(Vec::new());
        };
        let mut line = format!("    {}. {label}", i + 1);
        if option["recommended"].as_bool() == Some(true) {
            line += &format!(" ({})", text::text("mailbox.choices_recommended", en, &[]));
        }
        if let Some(impact) = option["impact"].as_str() {
            line += &format!(" — {impact}");
        }
        lines.push(line);
    }
    Ok(lines)
}

pub struct Message {
    pub id: String,
    pub kind: String,
    pub sender: String,
    pub to_type: String,
    pub to_value: Option<String>,
    pub ticket_key: Option<String>,
    pub subject: Option<String>,
    pub body: String,
    pub refs: Vec<String>,
    pub priority: String,
    pub state: String,
    pub tags: Vec<String>,
}

/// git_scan.TICKET_RE. \b·\d 는 Python 처럼 유니코드 기준
fn ticket_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b([A-Z][A-Z0-9]+-\d+)\b").expect("ticket regex"))
}

pub fn extract_ticket(text: &str) -> Option<String> {
    ticket_re().captures(text).map(|c| c[1].to_string())
}

/// json.loads(refs or "[]"). 문자열 목록·null 이 아닌 값은 Python 이 다르게 다루므로(문자열이면 글자 단위로 이음 등) 넘김
pub fn parse_refs(raw: Option<String>) -> Result<Vec<String>, Delegate> {
    let raw = raw.filter(|s| !s.is_empty()).unwrap_or_else(|| "[]".into());
    match serde_json::from_str::<Value>(&raw) {
        Ok(Value::Null) => Ok(vec![]),
        Ok(Value::Array(items)) => items
            .into_iter()
            .map(|v| match v {
                Value::String(s) => Ok(s),
                _ => crate::delegate("refs 항목이 문자열이 아님"),
            })
            .collect(),
        _ => crate::delegate("refs 가 JSON 목록이 아님"),
    }
}

/// Delegate policy rendering to Python for roles and possible goal workers.
pub fn needs_policy(conn: &Connection, sid: &str) -> rusqlite::Result<bool> {
    conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM session_role WHERE session_id=?) OR \
         (EXISTS(SELECT 1 FROM goal WHERE state='open') AND \
          EXISTS(SELECT 1 FROM message WHERE kind='handoff' AND to_type || ':' || to_value='session:' || ?))",
        [sid, sid],
        |r| r.get(0),
    )
}

/// mailbox.pending_for: 이 세션이 아직 전달받지 않은, 만료 전 메시지
pub fn pending_for(
    conn: &Connection,
    session_id: &str,
    now: f64,
) -> Result<Vec<Message>, Delegate> {
    let agent: Option<String> = conn
        .query_row(
            "SELECT agent FROM agent_session WHERE session_id = ?",
            [session_id],
            |r| r.get(0),
        )
        .optional()?;
    let Some(agent) = agent else {
        return Ok(vec![]);
    };
    let worktrees: BTreeSet<String> = conn
        .prepare("SELECT worktree_path FROM session_worktree WHERE session_id = ?")?
        .query_map([session_id], |r| r.get(0))?
        .collect::<Result<_, _>>()?;
    let mut tickets: BTreeSet<String> =
        worktrees.iter().filter_map(|w| extract_ticket(w)).collect();
    if !worktrees.is_empty() {
        let marks = vec!["?"; worktrees.len()].join(",");
        let sql = format!("SELECT work_unit_id FROM worktree WHERE path IN ({marks}) AND work_unit_id NOT LIKE 'untracked:%'");
        let found: Vec<String> = conn
            .prepare(&sql)?
            .query_map(params_from_iter(worktrees.iter()), |r| r.get(0))?
            .collect::<Result<_, _>>()?;
        tickets.extend(found);
    }
    let mut stmt = conn.prepare(
        "SELECT id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, priority, state, tags FROM message m \
         WHERE (expires_at IS NULL OR expires_at > ?) \
         AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?) \
         AND (? = 'claude' OR NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id = m.id)) ORDER BY created_at, m.rowid",
    )?;
    // mailbox.pending_for: 도구 제한 hook 이 없는 에이전트는 다른 사람의 요청 표시가 붙은 메시지를 받지 않음
    let rows = stmt.query_map(params![now, session_id, agent], |r| {
        Ok((
            Message {
                id: r.get(0)?,
                kind: r.get(1)?,
                sender: r.get(2)?,
                to_type: r.get(3)?,
                to_value: r.get(4)?,
                ticket_key: r.get(5)?,
                subject: r.get(6)?,
                body: r.get(7)?,
                refs: vec![],
                priority: r.get(9)?,
                state: r.get(10)?,
                tags: vec![],
            },
            r.get::<_, Option<String>>(8)?,
            r.get::<_, Option<String>>(11)?,
        ))
    })?;
    let mut out = vec![];
    for row in rows {
        let (mut m, refs, tags) = row?;
        // Python 은 수신자 판정 전에 모든 행의 refs·tags 를 읽음 (깨진 값이 있으면 그 자리에서 실패)
        m.refs = parse_refs(refs)?;
        m.tags = parse_refs(tags)?;
        let v = m.to_value.as_deref();
        let matched = m.sender != session_id
            && match m.to_type.as_str() {
                "session" => v == Some(session_id),
                "ticket" => v.is_some_and(|v| tickets.contains(v)),
                "worktree" => v.is_some_and(|v| worktrees.contains(v)),
                "agent" => v == Some(agent.as_str()),
                "broadcast" => true,
                _ => false,
            };
        if matched {
            out.push(m);
        }
    }
    Ok(out)
}

/// hook._may_have_mail: 받을 수도 있는 메시지가 있는지 SQL 로 넉넉하게 봄 (정확한 판정은 pending_for)
/// mailbox.STATELESS_ACK_SQL: repeated reads must preserve a terminal handoff's acknowledgement time.
pub fn ack_stateless(conn: &Connection, id: &str, session: &str, now: f64) -> rusqlite::Result<()> {
    conn.execute(
        "UPDATE delivery SET acked_at = ?1 WHERE message_id = ?2 AND session_id = ?3 AND (acked_at IS NULL OR NOT EXISTS \
         (SELECT 1 FROM message WHERE id = ?2 AND kind = 'handoff' AND state IN ('completed', 'failed', 'declined')))",
        params![now, id, session],
    )?;
    Ok(())
}

pub fn may_have_mail(conn: &Connection, session_id: &str, now: f64) -> rusqlite::Result<bool> {
    Ok(conn
        .query_row(
            "SELECT 1 FROM message m WHERE (m.expires_at IS NULL OR m.expires_at > ?2) AND m.sender != ?1 \
             AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?1) AND ( \
              m.to_type = 'broadcast' \
              OR (m.to_type = 'session' AND m.to_value = ?1) \
              OR (m.to_type = 'agent' AND m.to_value = (SELECT agent FROM agent_session WHERE session_id = ?1)) \
              OR (m.to_type IN ('worktree', 'ticket') AND EXISTS (SELECT 1 FROM session_worktree sw \
                  LEFT JOIN worktree w ON w.path = sw.worktree_path WHERE sw.session_id = ?1 AND ( \
                  sw.worktree_path = m.to_value OR w.work_unit_id = m.to_value \
                  OR (m.to_type = 'ticket' AND instr(sw.worktree_path, m.to_value) > 0)))) \
             ) LIMIT 1",
            params![session_id, now],
            |_| Ok(()),
        )
        .optional()?
        .is_some())
}

/// mailbox.wake_eligible
pub fn wake_eligible(m: &Message) -> bool {
    m.priority == "wake" || m.kind == "handoff" || m.kind == "reply"
}

/// mailbox.mark_delivered
pub fn mark_delivered(
    conn: &Connection,
    messages: &[Message],
    session_id: &str,
    adapter: &str,
    now: f64,
) -> rusqlite::Result<()> {
    let mut stmt = conn.prepare_cached(
        "INSERT OR IGNORE INTO delivery (message_id, session_id, adapter, status, delivered_at) VALUES (?, ?, ?, 'delivered', ?)",
    )?;
    for m in messages {
        stmt.execute(params![m.id, session_id, adapter, now])?;
    }
    Ok(())
}

const USER_TEXT_MAX: usize = 500;

/// mailbox.caller_session: 이 프로세스를 부른 에이전트 세션 (CLAUDE_CODE_SESSION_ID, 없으면 STONER_LAUNCH_ID 가 이어진 세션).
/// 권한 근거가 아님: 작업 배정 표시 문구에만 씀
pub fn caller_session(conn: &Connection) -> rusqlite::Result<Option<String>> {
    match crate::db::env_nonempty("CLAUDE_CODE_SESSION_ID").or_else(|| crate::db::env_nonempty("STONER_LAUNCH_ID")) {
        Some(sid) => Ok(Some(crate::db::resolve_session(conn, &sid)?)),
        None => Ok(None),
    }
}

/// A matching environment claim still needs Python's process and session check.
pub fn sender_matches_environment(conn: &Connection, sender: &str) -> rusqlite::Result<bool> {
    Ok(match caller_session(conn)? {
        Some(caller) => crate::db::resolve_session(conn, sender)? == caller,
        None => false,
    })
}

/// mailbox.assignment_mark: verified dispatcher message or its recorded automatic reassignment.
/// message_unverified_sender 를 읽지 못하면(표가 없는 옛 DB) 표시 없음
pub fn assignment_mark(
    conn: &Connection,
    kind: &str,
    sender: &str,
    id: &str,
    en: bool,
) -> rusqlite::Result<Option<String>> {
    if !(kind == "handoff" || kind == "event") {
        return Ok(None);
    }
    let assigned = if sender == "stoner" {
        kind == "handoff"
            && conn
                .query_row(
                    "SELECT 1 FROM assignment WHERE handoff_id = ? AND verified_dispatcher_handoff_id IS NOT NULL",
                    [id],
                    |_| Ok(()),
                )
                .optional()?
                .is_some()
    } else {
        is_dispatcher(conn, sender)?
    };
    if !assigned {
        return Ok(None);
    }
    let unverified = conn
        .query_row("SELECT 1 FROM message_unverified_sender WHERE message_id = ?", [id], |_| Ok(()))
        .optional();
    Ok(match unverified {
        Ok(None) => Some(text::text("mailbox.dispatcher_assignment", en, &[])),
        _ => None,
    })
}

/// 기록이 옛 세션 ID 에 남아 있어도 이어진 세션(continued_in)이면 dispatcher (mailbox.is_dispatcher 와 같음)
pub fn is_dispatcher(conn: &Connection, sid: &str) -> rusqlite::Result<bool> {
    let me = crate::db::resolve_session(conn, sid)?;
    let recorded: Vec<String> = conn
        .prepare(
            "SELECT session_id FROM spawned_session UNION SELECT session_id FROM session_role \
             WHERE role = 'dispatcher'",
        )?
        .query_map([], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    for d in &recorded {
        if crate::db::resolve_session(conn, d)? == me {
            return Ok(true);
        }
    }
    Ok(false)
}

/// mailbox.direct_user_request: read the routed input's provenance independently of delivery guards.
fn direct_user_request(conn: &Connection, sender: &str, id: &str) -> rusqlite::Result<bool> {
    let Some(channel @ ("telegram" | "slack")) = sender.strip_prefix("external:") else {
        return Ok(false);
    };
    let allowed = crate::db::get_setting(conn, &format!("{channel}_allowed_users"))?.unwrap_or_default();
    let allowed = allowed.replace(' ', ",");
    let mut stmt = conn.prepare_cached(
        "SELECT author_id FROM inbound WHERE message_id = ?1 AND channel = ?2 AND status = 'routed' AND forwarded = 0 AND peer = 0",
    )?;
    let mut rows = stmt.query(params![id, channel])?;
    while let Some(row) = rows.next()? {
        let author: String = row.get(0)?;
        if allowed.split(',').map(py::strip).any(|u| !u.is_empty() && u == author) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Source mark shared by the native mailbox renderer and MCP inbox.
pub fn source_mark(
    conn: &Connection,
    kind: &str,
    sender: &str,
    id: &str,
    en: bool,
) -> rusqlite::Result<Option<String>> {
    if sender == "user" && kind == "event" {
        let sql = include_str!("../../src/stoner/shared/top_dispatch.sql");
        let recorded = conn.prepare_cached(sql)?.exists(params![id])?;
        return Ok(recorded.then(|| text::text("mailbox.top_dispatch", en, &[("id", id)])));
    }
    if sender.starts_with("external:") {
        let direct = kind == "handoff" && direct_user_request(conn, sender, id)?;
        return Ok(direct.then(|| text::text("mailbox.direct_user_request", en, &[])));
    }
    assignment_mark(conn, kind, sender, id, en)
}

/// Match a stored channel reference for display. Sender and references do not authenticate the caller.
pub fn user_request(
    conn: &Connection,
    kind: &str,
    sender: &str,
    refs: &[String],
) -> rusqlite::Result<Option<(String, String, String)>> {
    if kind != "handoff" || refs.is_empty() {
        return Ok(None);
    }
    let me = crate::db::resolve_session(conn, sender)?;
    if !is_dispatcher(conn, sender)? {
        return Ok(None);
    }
    for r in refs {
        let mid = r.strip_prefix('#').unwrap_or(r);
        let row: Option<(Option<String>, String, String, String)> = conn
            .query_row(
                "SELECT o.to_value, i.channel, i.author_id, i.text FROM message o JOIN inbound i ON i.message_id = o.id \
                 WHERE o.id = ? AND o.sender = 'external:' || i.channel AND o.to_type = 'session' AND i.forwarded = 0 AND i.peer = 0",
                [mid],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()?;
        let Some((to_value, channel, author, text)) = row else {
            continue;
        };
        if crate::db::resolve_session(conn, to_value.as_deref().unwrap_or_default())? != me {
            continue;
        }
        // ingress.allowed_users
        let allowed =
            crate::db::get_setting(conn, &format!("{channel}_allowed_users"))?.unwrap_or_default();
        if allowed
            .replace(' ', ",")
            .split(',')
            .map(py::strip)
            .any(|u| !u.is_empty() && u == author)
        {
            return Ok(Some((channel, mid.to_string(), text)));
        }
    }
    Ok(None)
}

/// mailbox.user_mark: (머리줄 끝에 붙일 표시, 원문 줄)
pub fn user_mark(
    conn: &Connection,
    kind: &str,
    sender: &str,
    refs: &[String],
    en: bool,
) -> rusqlite::Result<Option<(String, String)>> {
    let (mark, orig) = if let Some((channel, id, orig)) = user_request(conn, kind, sender, refs)? {
        (
            text::text("mailbox.user_request", en, &[("channel", &channel), ("id", &id)]),
            orig,
        )
    } else if let Some((id, orig)) = terminal_request(conn, kind, sender, refs)? {
        (text::text("mailbox.user_prompt", en, &[("id", &id)]), orig)
    } else {
        return Ok(None);
    };
    let cut = if orig.chars().count() > USER_TEXT_MAX {
        "…"
    } else {
        ""
    };
    let quoted = quote_line(orig.chars().take(USER_TEXT_MAX).collect()) + cut;
    Ok(Some((
        format!(" · {mark}"),
        text::text("mailbox.user_text", en, &[("text", &quoted)]),
    )))
}

/// mailbox.verified_terminal_request: dispatcher 터미널에 사용자가 직접 입력한 프롬프트 → (ID, 원문)
fn terminal_request(
    conn: &Connection,
    kind: &str,
    sender: &str,
    refs: &[String],
) -> rusqlite::Result<Option<(String, String)>> {
    if kind != "handoff" || refs.is_empty() || !is_dispatcher(conn, sender)? {
        return Ok(None);
    }
    let me = crate::db::resolve_session(conn, sender)?;
    for r in refs {
        let pid = r.strip_prefix('#').unwrap_or(r);
        let row: Option<(String, String)> = conn
            .query_row(
                "SELECT session_id, text FROM terminal_prompt WHERE id = ?",
                [pid],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        if let Some((sid, text)) = row {
            if crate::db::resolve_session(conn, &sid)? == me {
                return Ok(Some((pid.to_string(), text)));
            }
        }
    }
    Ok(None)
}

/// mailbox.render (conn 이 있을 때)
fn display_line(value: &str) -> String {
    py::splitlines(value).join(" ")
}

fn quote_line(value: String) -> String {
    py::dumps(&Value::String(value))
        .replace('\u{85}', "\\u0085")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029")
}

pub fn display_sender(sender: &str) -> String {
    if !sender.is_empty()
        && sender.bytes().all(|b| b.is_ascii_alphanumeric() || b"_:.@+-".contains(&b))
    {
        sender.to_owned()
    } else {
        quote_line(sender.to_owned())
    }
}

/// mailbox.metadata_lines. tags: handoff 의 작업 태그 → `tags: #a #b` (tags.label)
pub fn metadata_lines(ticket: Option<&str>, subject: Option<&str>, tags: &[String]) -> Vec<String> {
    let label = tags.iter().map(|n| format!("#{n}")).collect::<Vec<_>>().join(" ");
    [("ticket", ticket), ("subject", subject), ("tags", Some(label.as_str()))]
        .into_iter()
        .filter_map(|(name, value)| {
            value
                .filter(|v| !v.is_empty())
                .map(|v| format!("    {name}: {}", display_line(v)))
        })
        .collect()
}

/// mailbox.scope_line: 확인된 dispatcher 배정에 기록된 승인 범위 줄 (send --scope).
/// handoff_scope 를 읽지 못하면(표가 없는 옛 DB) 줄 없음
pub fn scope_line(
    conn: &Connection,
    kind: &str,
    sender: &str,
    id: &str,
    en: bool,
) -> rusqlite::Result<Option<String>> {
    if kind != "handoff" || assignment_mark(conn, kind, sender, id, en)?.is_none() {
        return Ok(None);
    }
    let scope: Option<String> = conn
        .query_row(
            "SELECT scope FROM handoff_scope WHERE message_id = ?",
            [id],
            |r| r.get(0),
        )
        .optional()
        .unwrap_or(None);
    let names: Vec<String> = scope
        .as_deref()
        .unwrap_or("")
        .split(',')
        .filter_map(|x| match x {
            "push" => Some(text::text("mailbox.scope_push", en, &[])),
            "pr" => Some(text::text("mailbox.scope_pr", en, &[])),
            _ => None,
        })
        .collect();
    if names.is_empty() {
        return Ok(None);
    }
    Ok(Some(text::text(
        "mailbox.scope_line",
        en,
        &[("scope", &names.join(" · "))],
    )))
}

/// mailbox.assignment_line (assignment.delivery_line): 할 일 handoff 의 `    task #<id> · epoch <n>` (M1b)
/// send --follow-up 으로 맡은 할 일에 붙은 handoff 는 `    할 일 #<id> 의 후속 지시` (task_followup)
pub fn assignment_line(
    conn: &Connection,
    kind: &str,
    id: &str,
    en: bool,
) -> rusqlite::Result<Option<String>> {
    if kind != "handoff" {
        return Ok(None);
    }
    let row: Option<(i64, i64)> = conn
        .query_row(
            "SELECT task_id, epoch FROM assignment WHERE handoff_id = ?",
            [id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    if let Some((task, epoch)) = row {
        return Ok(Some(format!("    task #{task} · epoch {epoch}")));
    }
    let task: Option<i64> = conn
        .query_row(
            "SELECT task_id FROM task_followup WHERE message_id = ?",
            [id],
            |r| r.get(0),
        )
        .optional()?;
    Ok(task.map(|task| {
        let id = task.to_string();
        format!(
            "    {}",
            crate::text::text("mailbox.follow_up_line", en, &[("id", &id)])
        )
    }))
}

/// 안내 판정에 쓰는 메시지 필드 (id, kind, sender, state)
pub struct HandoffRef<'a> {
    pub id: &'a str,
    pub kind: &'a str,
    pub sender: &'a str,
    pub state: &'a str,
}

/// mailbox.open_handoff: 끝나지 않은 handoff (submitted·accepted)
fn open_handoff(m: &HandoffRef) -> bool {
    m.kind == "handoff" && matches!(m.state, "submitted" | "accepted")
}

/// mailbox.startable: 열린 handoff 중 사용자 채널 요청(external:) 또는 확인된 dispatcher 배정
fn startable(conn: &Connection, m: &HandoffRef, en: bool) -> rusqlite::Result<bool> {
    if !open_handoff(m) {
        return Ok(false);
    }
    if m.sender.starts_with("external:") {
        return direct_user_request(conn, m.sender, m.id);
    }
    Ok(assignment_mark(conn, m.kind, m.sender, m.id, en)?.is_some())
}

/// mailbox.handoff_lines (#244): 열린 handoff 가 있으면 ack 안내, 그중 착수할 수 있는 것은 ID 를 밝힌 착수 안내
pub fn handoff_lines(conn: &Connection, messages: &[HandoffRef], en: bool) -> rusqlite::Result<Vec<String>> {
    if !messages.iter().any(open_handoff) {
        return Ok(Vec::new());
    }
    let mut ids = Vec::new();
    for m in messages {
        if startable(conn, m, en)? {
            ids.push(format!("#{}", m.id));
        }
    }
    let mut lines = vec![text::text("mailbox.handoff_ack", en, &[])];
    if !ids.is_empty() {
        lines.push(text::text("mailbox.handoff_start", en, &[("ids", &ids.join(", "))]));
    }
    Ok(lines)
}

pub fn render(conn: &Connection, messages: &[Message], en: bool) -> rusqlite::Result<String> {
    let mut lines = vec![text::text(
        "mailbox.header",
        en,
        &[("n", &messages.len().to_string())],
    )];
    for m in messages {
        let state = if m.kind == "handoff" {
            format!("/{}", m.state)
        } else {
            String::new()
        };
        let mut head = format!("- #{} [{}{}] from {}", m.id, m.kind, state, display_sender(&m.sender));
        // mailbox.head_marks: 출처 표시 · 채널/터미널 원문 표시 순서
        if let Some(source) = source_mark(conn, &m.kind, &m.sender, &m.id, en)? {
            head += &format!(" · {source}");
        }
        let mark = user_mark(conn, &m.kind, &m.sender, &m.refs, en)?;
        if let Some((suffix, _)) = &mark {
            head += suffix;
        }
        lines.push(head);
        if let Some((_, line)) = mark {
            lines.push(line);
        }
        lines.extend(metadata_lines(m.ticket_key.as_deref(), m.subject.as_deref(), &m.tags));
        lines.extend(
            py::splitlines(&m.body)
                .into_iter()
                .map(|l| format!("    {l}")),
        );
        if m.kind == "reply" {
            lines.extend(choice_lines(conn, &m.id, en)?);
        }
        if !m.refs.is_empty() {
            lines.push(format!("    refs: {}", display_line(&m.refs.join(", "))));
        }
        lines.extend(assignment_line(conn, &m.kind, &m.id, en)?);
        lines.extend(scope_line(conn, &m.kind, &m.sender, &m.id, en)?);
    }
    let refs: Vec<HandoffRef> = messages
        .iter()
        .map(|m| HandoffRef {
            id: &m.id,
            kind: &m.kind,
            sender: &m.sender,
            state: &m.state,
        })
        .collect();
    lines.extend(handoff_lines(conn, &refs, en)?);
    lines.push(text::text("mailbox.footer", en, &[]));
    Ok(lines.join("\n"))
}
