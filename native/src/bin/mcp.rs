//! stoner-mcp — `stoner mcp`(src/stoner/mcp_server.py) 의 Rust 구현. 에이전트 세션마다 하나씩 떠 있는 프로세스라
//! 메모리를 적게 쓰는 게 목적.
//!
//! 여기서 처리: initialize·tools/list·ping, DB 만 읽고 쓰는 도구(inbox·ack·memo·memos·memo_edit·memo_done)의 정상 경로,
//! (state 가 있는 ack 와 handoff·답장 send 는 할 일표(tasks.py) 기록 때문에 Python)
//! 살아 있는 Claude 외 세션이 없을 때의 send (있으면 cmux·herdr 알림을 보내야 해서 Python. tags 가 있어도 Python).
//! 나머지는 요청 한 줄을 그대로 한 번짜리 Python(mcp_server.handle)에 넘겨 그 응답을 돌려줌:
//! who(세션 생존 판정이 ~/.claude/sessions·ps·lsof 를 봄 → agents.live_sessions 한 곳에서만 판정)·status·report,
//! 오류 경로(없는 메모·빈 메모·알 수 없는 도구·예상 밖 인자 모양 → Python 의 예외 문구 그대로),
//! DB 없음·스키마 버전 다름(Python 이 만들거나 마이그레이션).
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::{Duration, SystemTime};
use stoner_native::py;
use stoner_native::{db, delegate, mailbox, python, text, Delegate};

const PROTOCOL_VERSION: &str = "2025-06-18";
const KINDS: [&str; 3] = ["event", "handoff", "reply"];
// 그 밖의 주소(role·channel·user·new)는 Python 에 넘김 (dispatcher 경유·채널 전송·작업 세션 띄우기)
const TO_TYPES: [&str; 5] = ["session", "ticket", "worktree", "agent", "broadcast"];
const TTL: f64 = 3.0 * 86400.0;
const BODY_LIMIT: usize = 4000;
const NATIVE_TOOLS: [&str; 7] = [
    "send",
    "inbox",
    "ack",
    "memo",
    "memos",
    "memo_edit",
    "memo_done",
];

type Args = Map<String, Value>;
type R<T> = Result<T, Delegate>;

struct Server {
    /// mcp_server.ROOT 처럼 시작할 때 한 번 정함
    root: String,
    /// #234: 실행 파일 (띄운 경로, 그 경로의 실제 파일)·시작 시각. 업그레이드로 바뀌었는지 비교
    exe: Option<(PathBuf, PathBuf)>,
    started: SystemTime,
}

fn bad_arg<T>() -> R<T> {
    delegate("인자 모양이 예상과 다름")
}

/// args.get(key) 가 문자열이거나 없음(None·null)일 때만. 다른 모양은 Python 에 넘김
fn s_opt<'a>(a: &'a Args, key: &str) -> R<Option<&'a str>> {
    match a.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => Ok(Some(s)),
        Some(_) => bad_arg(),
    }
}

fn s_req<'a>(a: &'a Args, key: &str) -> R<&'a str> {
    match a.get(key) {
        Some(Value::String(s)) => Ok(s),
        _ => bad_arg(),
    }
}

/// args.get(key) or None — 빈 문자열은 None
fn s_truthy<'a>(a: &'a Args, key: &str) -> R<Option<&'a str>> {
    Ok(s_opt(a, key)?.filter(|s| !s.is_empty()))
}

/// args.get("session") or os.environ.get("CLAUDE_CODE_SESSION_ID")
fn session(a: &Args) -> R<Option<String>> {
    Ok(match s_truthy(a, "session")? {
        Some(s) => Some(s.to_string()),
        None => std::env::var("CLAUDE_CODE_SESSION_ID").ok(),
    })
}

/// int(args["id"]) 중 정수와 숫자만 든 문자열. 그 밖은 Python 에 넘김
fn int_id(a: &Args) -> R<i64> {
    match a.get("id") {
        Some(Value::Number(n)) if n.is_i64() => Ok(n.as_i64().unwrap_or_default()),
        Some(Value::String(s)) => {
            let t = py::strip(s);
            let digits = t.strip_prefix(['+', '-']).unwrap_or(t);
            if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
                t.parse().or_else(|_| bad_arg())
            } else {
                bad_arg()
            }
        }
        _ => bad_arg(),
    }
}

// ---------- send ----------

/// adapters.push 가 알림을 보낼 대상이 있는지. 있으면 Python 이 보내기·알림을 한 트랜잭션으로 함
fn has_live_non_claude(conn: &Connection) -> R<bool> {
    let mut stmt =
        conn.prepare("SELECT pid FROM agent_session WHERE ended_at IS NULL AND agent != 'claude'")?;
    let pids = stmt
        .query_map([], |r| r.get::<_, Option<i64>>(0))?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(pids.into_iter().any(db::alive))
}

fn send(conn: &Connection, a: &Args, now: f64, en: bool) -> R<String> {
    let sender = session(a)?
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "user".into());
    // Python rejects reserved sender names at the shared send boundary.
    if sender == "stoner" || sender.starts_with("external:") {
        return delegate("reserved sender");
    }
    let mut kind = match a.get("kind") {
        None => "event",
        Some(Value::String(s)) => s.as_str(),
        Some(_) => return bad_arg(),
    };
    let to = s_req(a, "to")?;
    if a.contains_key("engine") || a.contains_key("model") || a.contains_key("light") {
        return delegate("managed launch profile → Python");
    }
    let body = s_req(a, "body")?;
    let subject = s_opt(a, "subject")?;
    let mut ticket = s_opt(a, "ticket")?.map(String::from);
    let reply_to = s_opt(a, "reply_to")?;
    let refs: Vec<&str> = match a.get("refs") {
        None => vec![],
        Some(Value::Array(items)) => items
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()
            .map_or_else(bad_arg, Ok)?,
        Some(_) => return bad_arg(),
    };
    // 할 일표: dispatcher 가 넘긴 handoff(refs 없어도)·답장은 Python(tasks.on_send)이 기록
    if kind == "handoff" || reply_to.is_some() || a.contains_key("choices") {
        return delegate("할 일표 → tasks.on_send");
    }
    // asks: dispatcher 가 넘겨받은 질문에 버튼을 붙임 (remote.attach_asks). 검증·기록은 Python 이 함
    if a.get("asks").is_some_and(|v| !v.is_null()) {
        return delegate("asks → remote.attach_asks");
    }
    // tags·tag_new: 이름 정리·정의 검사·handoff 검사·태그 기록은 Python 한 곳 (tags.py)
    if a.get("tags").is_some_and(py::truthy) || a.get("tag_new").is_some_and(py::truthy) {
        return delegate("tags → mailbox.send");
    }
    // require: M8 능력 판정·경고·거절은 Python 한 곳 (engine_capabilities.send_plan, CLI send --require 와 같음)
    if a.get("require").is_some_and(py::truthy) {
        return delegate("require → engine_capabilities");
    }
    if has_live_non_claude(conn)? {
        return delegate("Claude 외 살아 있는 세션 → adapters.push");
    }
    // mailbox.via_dispatcher: dispatcher 경유·긴 본문 경고는 Python 한 곳에서 판정
    let dispatcher: Option<i64> = conn
        .query_row(
            "SELECT 1 FROM session_role WHERE role = 'dispatcher'",
            [],
            |r| r.get(0),
        )
        .optional()?;
    if dispatcher.is_some() {
        return delegate("dispatcher 있음 → mailbox.via_dispatcher");
    }
    let warn = db::get_setting(conn, "message_warn_chars")?.unwrap_or_else(|| "600".into());
    match warn.trim().parse::<usize>() {
        Ok(limit) if limit == 0 || body.chars().count() <= limit => {}
        _ if warn.is_empty() => {}
        _ => return delegate("긴 본문 경고·설정값 해석 → mailbox.via_dispatcher"),
    }
    // mailbox.send: 표시가 붙을 메시지는 받는 쪽 에이전트 판정(Claude 외 거부)을 Python 이 함
    let guarded_send: Option<i64> = conn
        .query_row(
            "SELECT 1 FROM session_guard WHERE session_id = ?1 UNION ALL \
             SELECT 1 FROM guard_pending WHERE at >= ?2 LIMIT 1",
            params![sender, now - 10.0],
            |r| r.get(0),
        )
        .optional()?;
    if guarded_send.is_some() {
        return delegate("보호 표시가 붙을 메시지");
    }
    // store guard_on_ref: refs 가 표시 메시지를 가리키면 표시가 따라감 → 받는 쪽 판정은 Python 이 함
    for r in &refs {
        if let Some(id) = r.strip_prefix('#') {
            let hit: Option<i64> = conn
                .query_row("SELECT 1 FROM message_guard WHERE message_id = ?", [id], |r| r.get(0))
                .optional()?;
            if hit.is_some() {
                return delegate("보호 표시가 붙을 메시지");
            }
        }
    }
    let (mut to_type, mut to_value) = match to {
        "broadcast" => ("broadcast", None),
        _ => match to.split_once(':') {
            Some((head, tail)) => (head, Some(tail.to_string())),
            None => (to, Some(String::new())),
        },
    };
    if let Some(rt) = reply_to.filter(|s| !s.is_empty()) {
        let orig: Option<(String, Option<String>)> = conn
            .query_row(
                "SELECT sender, ticket_key FROM message WHERE id = ?",
                [rt],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let Some((orig_sender, orig_ticket)) = orig else {
            return delegate("답장 대상 없음");
        };
        if !db::session_exists(conn, &orig_sender)? {
            return delegate("답장 대상 발신자가 세션이 아님");
        }
        kind = "reply";
        to_type = "session";
        to_value = Some(orig_sender);
        if ticket.as_deref().is_none_or(str::is_empty) {
            ticket = orig_ticket;
        }
    }
    // mailbox.send: 검증 실패(ValueError)는 Python 문구로
    let mut to_value = to_value.filter(|v| !v.is_empty());
    if !KINDS.contains(&kind)
        || !TO_TYPES.contains(&to_type)
        || (to_type != "broadcast" && to_value.is_none())
    {
        return delegate("mailbox.send 검증 실패");
    }
    let msg_id = stoner_native::token_hex4();
    if to_type == "session" {
        if !db::session_exists(conn, to_value.as_deref().unwrap_or_default())? {
            return delegate("session prefix or missing recipient → mailbox.session_target");
        }
        to_value = Some(db::resolve_session(
            conn,
            to_value.as_deref().unwrap_or_default(),
        )?);
    }
    if to_type == "ticket" && ticket.as_deref().is_none_or(str::is_empty) {
        ticket = to_value.clone();
    }
    if mailbox::sender_matches_environment(conn, &sender)? {
        return delegate("sender process identity → mailbox.sender_verified");
    }
    let body: String = body.chars().take(BODY_LIMIT).collect();
    let tx = conn.unchecked_transaction()?;
    tx.execute(
        "INSERT INTO message (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, reply_to, priority, \
         state, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params![msg_id, kind, sender, to_type, to_value, ticket, subject, body, py::dumps_ascii_list(&refs), reply_to,
                "normal", if kind == "handoff" { "submitted" } else { "open" }, now, now + TTL],
    )?;
    tx.execute("INSERT INTO message_unverified_sender (message_id) VALUES (?)", params![msg_id])?;
    tx.commit()?;
    Ok(text::text("mcp.sent", en, &[("id", &msg_id)]))
}

// ---------- inbox · ack ----------

fn inbox(conn: &Connection, a: &Args, en: bool) -> R<String> {
    let Some(sid) = session(a)?.filter(|s| !s.is_empty()) else {
        return delegate("session 없음");
    };
    let mut stmt = conn.prepare(
        "SELECT m.id, m.kind, m.sender, m.subject, m.body, m.state, m.refs, d.acked_at, m.tags \
         FROM message m JOIN delivery d ON d.message_id = m.id WHERE d.session_id = ? ORDER BY m.created_at DESC, m.rowid LIMIT ?",
    )?;
    type Row = (
        String,
        String,
        String,
        Option<String>,
        String,
        String,
        Option<String>,
        Option<f64>,
        Option<String>,
    );
    let rows = stmt
        .query_map(params![sid, 50], |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
                r.get(7)?,
                r.get(8)?,
            ))
        })?
        .collect::<Result<Vec<Row>, _>>()?;
    let mut lines = Vec::new();
    let mut seen = Vec::new(); // mailbox.handoff_lines 판정용 (id, kind, sender, state) (#244)
    for (id, kind, sender, subject, body, state, refs, acked, tags) in rows {
        seen.push((id.clone(), kind.clone(), sender.clone(), state.clone()));
        // mailbox.inbox 가 refs 를 json.loads 함: 깨진 refs 면 Python 오류 문구로
        if serde_json::from_str::<Value>(refs.as_deref().filter(|s| !s.is_empty()).unwrap_or("[]"))
            .is_err()
        {
            return delegate("refs 가 JSON 이 아님");
        }
        let mark = if acked.is_some_and(|x| x != 0.0) {
            text::text("mcp.read", en, &[])
        } else {
            text::text("mcp.unread", en, &[])
        };
        // mailbox.head_marks: 출처 표시가 앞, 그다음 채널/터미널 원문 표시
        let source = mailbox::source_mark(conn, &kind, &sender, &id, en)?
            .map_or(String::new(), |m| format!(" · {m}"));
        let user = if kind == "handoff" {
            mailbox::user_mark(conn, &kind, &sender, &mailbox::parse_refs(refs)?, en)?
                .map_or(String::new(), |(suffix, line)| format!("{suffix}\n{line}"))
        } else {
            String::new()
        };
        lines.push(format!("#{id} [{kind}/{state}] {mark} from {}{source}{user}", mailbox::display_sender(&sender)));
        lines.extend(mailbox::metadata_lines(None, subject.as_deref(), &mailbox::parse_refs(tags)?));
        lines.extend(py::splitlines(&body).into_iter().map(|line| format!("    {line}")));
        if kind == "reply" {
            lines.extend(mailbox::choice_lines(conn, &id, en)?);
        }
        lines.extend(mailbox::assignment_line(conn, &kind, &id)?);
    }
    let refs: Vec<mailbox::HandoffRef> = seen
        .iter()
        .map(|(id, kind, sender, state)| mailbox::HandoffRef {
            id,
            kind,
            sender,
            state,
        })
        .collect();
    lines.extend(mailbox::handoff_lines(conn, &refs, en)?);
    Ok(if lines.is_empty() {
        text::text("mcp.inbox_empty", en, &[])
    } else {
        lines.join("\n")
    })
}

fn ack(conn: &Connection, a: &Args, now: f64, en: bool, states: &[String]) -> R<String> {
    let Some(sid) = session(a)?.filter(|s| !s.is_empty()) else {
        return delegate("session 없음");
    };
    let id = s_req(a, "id")?;
    let state = s_truthy(a, "state")?;
    if state.is_some_and(|s| !states.iter().any(|x| x == s)) {
        return delegate("도구 정의에 없는 state");
    }
    if state.is_some() {
        return delegate("할 일표 → tasks.on_ack");
    }
    let tx = conn.unchecked_transaction()?;
    // mailbox.STATELESS_ACK_SQL: 끝난 handoff 의 확인 시각(완료 시각·옛 기록의 완료 상한)은 다시 읽어도 안 옮김
    tx.execute(
        "UPDATE delivery SET acked_at = ?1 WHERE message_id = ?2 AND session_id = ?3 AND (acked_at IS NULL OR NOT EXISTS \
         (SELECT 1 FROM message WHERE id = ?2 AND kind = 'handoff' AND state IN ('completed', 'failed', 'declined')))",
        params![now, id, sid],
    )?;
    tx.commit()?;
    Ok(text::text("mcp.acked", en, &[("id", id)]))
}

// ---------- memo ----------

struct Memo {
    id: i64,
    body: String,
    unit: Option<String>,
    created_at: f64,
    done_at: Option<f64>,
    /// memo.Memo.special: 종류·근거·기한·사용자용 표시가 있거나 머리표로 시작 → 줄 모양·검사가 달라서 Python 에 넘김
    special: bool,
}

const MEMO_COLUMNS: &str =
    "id, body, work_unit_id, created_at, done_at, kind, source, until_at, for_user";

/// memo._BODY_TAGS: 본문이 이걸로 시작하면 종류가 있는 메모 (approved 는 근거 확인이 필요) → Python
const MEMO_TAGS: [&str; 8] = [
    "[APPROVED]",
    "[PENDING]",
    "[DONE]",
    "[NOTE]",
    "[승인]",
    "[대기]",
    "[완료 기록]",
    "[완료]",
];

fn tagged(body: &str) -> bool {
    let head = body.trim_start();
    MEMO_TAGS.iter().any(|t| head.starts_with(t))
}

/// 종류·근거·기한·사용자용·묶어 보기 인자가 있으면 Python (memo.add·edit 의 approved 근거 확인, memo.by_kind)
fn kind_args(a: &Args) -> bool {
    ["kind", "source", "until", "for_user", "by_kind"]
        .iter()
        .any(|k| a.get(*k).is_some_and(|v| !v.is_null()))
}

fn memo_row(r: &rusqlite::Row) -> rusqlite::Result<Memo> {
    let body: String = r.get(1)?;
    let kind: Option<String> = r.get(5)?;
    let source: Option<String> = r.get(6)?;
    let until: Option<f64> = r.get(7)?;
    let for_user: Option<i64> = r.get(8)?;
    let special = kind.is_some_and(|k| !k.is_empty())
        || source.is_some_and(|s| !s.is_empty())
        || until.is_some()
        || for_user.is_some_and(|f| f != 0)
        || tagged(&body);
    Ok(Memo {
        id: r.get(0)?,
        body,
        unit: r.get(2)?,
        created_at: r.get(3)?,
        done_at: r.get(4)?,
        special,
    })
}

fn memo_get(conn: &Connection, id: i64) -> R<Option<Memo>> {
    Ok(conn
        .query_row(
            &format!("SELECT {MEMO_COLUMNS} FROM memo WHERE id = ?"),
            [id],
            memo_row,
        )
        .optional()?)
}

/// memo._unit_for: cwd 가 속한 가장 깊은 worktree 의 (작업 단위, 경로). 기준 checkout 은 작업 단위로 안 봄
fn unit_for(conn: &Connection, cwd: &str) -> R<(Option<String>, Option<String>)> {
    let mut stmt =
        conn.prepare("SELECT path, work_unit_id, is_base FROM worktree WHERE removed_at IS NULL")?;
    let rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, i64>(2)?,
        ))
    })?;
    let mut best: Option<(String, String, i64)> = None;
    for row in rows {
        let (path, unit, is_base) = row?;
        let inside = cwd == path || cwd.starts_with(&format!("{}/", path.trim_end_matches('/')));
        if inside
            && best
                .as_ref()
                .is_none_or(|b| path.chars().count() > b.0.chars().count())
        {
            best = Some((path, unit, is_base));
        }
    }
    Ok(match best {
        None => (None, None),
        Some((path, unit, is_base)) => ((is_base == 0).then_some(unit), Some(path)),
    })
}

// Match the title preview length in Python's memo.py.
const MEMO_TITLE_PREVIEW_LIMIT: usize = 80;

fn memo_line(m: &Memo, now: f64, root: &str, en: bool) -> String {
    let unit = match m.unit.as_deref().filter(|u| !u.is_empty()) {
        None => "-".to_string(),
        Some(u) => {
            let u = u.strip_prefix("untracked:").unwrap_or(u);
            u.strip_prefix(&format!("{}/", root.trim_end_matches('/')))
                .unwrap_or(u)
                .to_string()
        }
    };
    let mark = if m.done_at.is_some_and(|x| x != 0.0) {
        "✓"
    } else {
        "·"
    };
    let lines = py::splitlines(&m.body);
    let first = lines.first().copied().unwrap_or("");
    let title = if first.chars().count() > MEMO_TITLE_PREVIEW_LIMIT {
        first
            .chars()
            .take(MEMO_TITLE_PREVIEW_LIMIT - 1)
            .collect::<String>()
            + "…"
    } else {
        first.to_string()
    };
    let note = if lines.len() > 1 {
        let n = (lines.len() - 1).to_string();
        format!("  ({})", text::text("mcp.memo_more_lines", en, &[("n", &n)]))
    } else {
        String::new()
    };
    format!(
        "{} #{:<4} {:<8} [{}] {}{}",
        mark,
        m.id,
        text::ago(Some(m.created_at), now, en),
        unit,
        title,
        note
    )
}

// Let Python validate explicit titles and produce the hint for long untitled input.
fn needs_memo_formatting(a: &Args, body: &str) -> bool {
    let body = py::strip(body);
    a.get("title").is_some_and(|value| !value.is_null())
        || (body.chars().count() > MEMO_TITLE_PREVIEW_LIMIT && py::splitlines(body).len() == 1)
}

impl Server {
    fn memo_add(&self, conn: &Connection, a: &Args, now: f64, en: bool) -> R<String> {
        let body = s_req(a, "body")?;
        if !a.get("title").is_some_and(|value| value.as_str().is_some_and(|title| !title.trim().is_empty())) {
            return delegate("제목 없는 새 메모"); // Python 이 '제목 필수' 로 거절
        }
        if needs_memo_formatting(a, body) {
            return delegate("메모 제목 처리");
        }
        if kind_args(a) || tagged(body) {
            return delegate("종류가 있는 메모");
        }
        let ticket = s_truthy(a, "ticket")?;
        let author = session(a)?;
        let cwd = std::env::current_dir().map_err(|e| Delegate(e.to_string()))?;
        let (unit, path) = unit_for(conn, &cwd.to_string_lossy())?;
        let tx = conn.unchecked_transaction()?;
        tx.execute(
            "INSERT INTO memo (body, author, work_unit_id, worktree_path, created_at) VALUES (?, ?, ?, ?, ?)",
            params![py::strip(body), author, ticket.map(String::from).or(unit), path, now],
        )?;
        let id = tx.last_insert_rowid();
        tx.commit()?;
        let m = memo_get(conn, id)?.ok_or(Delegate("방금 남긴 메모가 없음".into()))?;
        Ok(text::text("mcp.memo_saved", en, &[]) + "\n" + &memo_line(&m, now, &self.root, en))
    }

    fn memo_edit(&self, conn: &Connection, a: &Args, now: f64, en: bool) -> R<String> {
        let id = int_id(a)?;
        let body = s_req(a, "body")?;
        if needs_memo_formatting(a, body) {
            return delegate("메모 제목 처리");
        }
        if kind_args(a) || tagged(body) {
            return delegate("종류가 있는 메모");
        }
        match memo_get(conn, id)? {
            None => return delegate("없는 메모"),
            Some(m) if m.special => return delegate("종류가 있는 메모"),
            Some(_) if py::strip(body).is_empty() => return delegate("빈 내용"),
            Some(_) => {}
        }
        let tx = conn.unchecked_transaction()?;
        tx.execute(
            "UPDATE memo SET body = ?, changed_at = ? WHERE id = ?",
            params![py::strip(body), now, id],
        )?;
        tx.commit()?;
        let m = memo_get(conn, id)?.ok_or(Delegate("메모 없음".into()))?;
        Ok(text::text("mcp.memo_updated", en, &[]) + "\n" + &memo_line(&m, now, &self.root, en))
    }

    fn memo_done(&self, conn: &Connection, a: &Args, now: f64, en: bool) -> R<String> {
        let id = int_id(a)?;
        let undo = a.get("undo").is_some_and(py::truthy);
        match memo_get(conn, id)? {
            None => return delegate("없는 메모"),
            Some(m) if m.special => return delegate("종류가 있는 메모"),
            Some(_) => {}
        }
        let tx = conn.unchecked_transaction()?;
        tx.execute(
            "UPDATE memo SET done_at = ?, changed_at = ? WHERE id = ?",
            params![(!undo).then_some(now), now, id],
        )?;
        tx.commit()?;
        let m = memo_get(conn, id)?.ok_or(Delegate("메모 없음".into()))?;
        Ok(memo_line(&m, now, &self.root, en))
    }

    /// memo.find + 줄 모양
    fn memos(&self, conn: &Connection, a: &Args, now: f64, en: bool) -> R<String> {
        if a.get("id").is_some_and(|value| !value.is_null()) {
            return delegate("메모 전체 보기");
        }
        let include_done = a.get("include_done").is_some_and(py::truthy);
        if kind_args(a) {
            return delegate("종류별 메모");
        }
        let unit = s_truthy(a, "ticket")?;
        let query = s_truthy(a, "query")?;
        let mut wheres: Vec<&str> = vec![];
        let mut binds: Vec<String> = vec![];
        if !include_done {
            wheres.push("done_at IS NULL");
        }
        if let Some(u) = unit {
            wheres.push("work_unit_id = ?");
            binds.push(u.to_string());
        }
        if let Some(q) = query {
            wheres.push("body LIKE ?");
            binds.push(format!("%{q}%"));
        }
        let filter = if wheres.is_empty() {
            String::new()
        } else {
            format!(" WHERE {}", wheres.join(" AND "))
        };
        let sql = format!("SELECT {MEMO_COLUMNS} FROM memo{filter} ORDER BY done_at IS NOT NULL, created_at DESC LIMIT ?");
        let mut stmt = conn.prepare(&sql)?;
        let limit = 100i64;
        let mut bind_refs: Vec<&dyn rusqlite::ToSql> =
            binds.iter().map(|b| b as &dyn rusqlite::ToSql).collect();
        bind_refs.push(&limit);
        let rows = stmt
            .query_map(bind_refs.as_slice(), memo_row)?
            .collect::<Result<Vec<_>, _>>()?;
        if rows.iter().any(|m| m.special) {
            return delegate("종류가 있는 메모");
        }
        let out: Vec<String> = rows
            .iter()
            .map(|m| memo_line(m, now, &self.root, en))
            .collect();
        Ok(if out.is_empty() {
            text::text("mcp.memo_none", en, &[])
        } else {
            out.join("\n")
        })
    }

    fn call(
        &self,
        conn: &Connection,
        name: &str,
        a: &Args,
        en: bool,
        states: &[String],
    ) -> R<String> {
        let now = stoner_native::now();
        // stoner 가 띄운 Codex 작업 세션의 예약 ID 가 아직 실제 ID 와 안 이어졌으면 Python 이 이음 (mcp_server.call)
        if let Some(launch) = db::env_nonempty("STONER_LAUNCH_ID") {
            let reserved: Option<i64> = conn
                .query_row("SELECT 1 FROM codex_launch WHERE launch_id = ?", params![launch], |r| r.get(0))
                .optional()?;
            if reserved.is_some() {
                return delegate("Codex 예약 ID 연결");
            }
        }
        match name {
            "send" => send(conn, a, now, en),
            "inbox" => inbox(conn, a, en),
            "ack" => ack(conn, a, now, en, states),
            "memo" => self.memo_add(conn, a, now, en),
            "memos" => self.memos(conn, a, now, en),
            "memo_edit" => self.memo_edit(conn, a, now, en),
            "memo_done" => self.memo_done(conn, a, now, en),
            _ => delegate("Python 이 처리하는 도구"),
        }
    }

    /// 응답 JSON (None 은 notification). Err 면 이 요청을 Python 에 넘김
    fn handle(&self, req: &Map<String, Value>) -> R<Option<Value>> {
        let id = match req.get("id") {
            None | Some(Value::Null) => return Ok(None),
            Some(id) => id,
        };
        // DB 가 없거나 스키마가 다르면 Python 이 만들고 맞춤 (그 뒤 요청부터 여기서 처리)
        let conn = db::open()?;
        let en = text::is_en(Some(&conn));
        let result = match req.get("method").and_then(Value::as_str) {
            Some("initialize") => json!({
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                "serverInfo": {"name": "stoner", "version": env!("CARGO_PKG_VERSION")},
                "instructions": text::text("mcp.instructions", en, &[])}),
            Some("tools/list") => json!({"tools": text::visible_mcp_tools(&conn, en)?}),
            Some("ping") => json!({}),
            Some("tools/call") => {
                let empty = Map::new();
                let params = match req.get("params") {
                    Some(Value::Object(m)) => m,
                    Some(v) if py::truthy(v) => return bad_arg(),
                    _ => &empty,
                };
                let Some(Value::String(name)) = params.get("name") else {
                    return bad_arg();
                };
                let args = match params.get("arguments") {
                    Some(Value::Object(m)) => m,
                    Some(v) if py::truthy(v) => return bad_arg(),
                    _ => &empty,
                };
                if !NATIVE_TOOLS.contains(&name.as_str()) {
                    return delegate("Python 이 처리하는 도구");
                }
                let text = self.call(&conn, name, args, en, &ack_states())?;
                json!({"content": [{"type": "text", "text": text}], "isError": false})
            }
            _ => return delegate("지원 안 하는 메서드 → Python 오류 응답"),
        };
        Ok(Some(json!({"jsonrpc": "2.0", "id": id, "result": result})))
    }
}

/// ack 도구 정의의 state enum (shared/mcp_tools.json). 그 밖의 값은 Python 이 판정
fn ack_states() -> Vec<String> {
    let tools = text::mcp_tools(false);
    tools
        .as_array()
        .and_then(|ts| ts.iter().find(|t| t["name"] == "ack"))
        .and_then(|t| t["inputSchema"]["properties"]["state"]["enum"].as_array())
        .map(|e| {
            e.iter()
                .filter_map(|v| v.as_str().map(String::from))
                .collect()
        })
        .unwrap_or_default()
}

/// mcp_server.main 의 한 줄 처리와 같음 (JSON 해석 실패 응답 포함)
const PY_SCRIPT: &str = r#"import json, sys
from stoner import mcp_server
try:
    req = json.loads(sys.stdin.read())
except json.JSONDecodeError:
    r = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
else:
    r = mcp_server.handle(req)
if r is not None:
    print(json.dumps(r, ensure_ascii=False))
"#;

fn rpc_error(id: Option<&Value>, code: i64, message: &str) -> String {
    py::dumps(
        &json!({"jsonrpc": "2.0", "id": id.cloned().unwrap_or(Value::Null), "error": {"code": code, "message": message}}),
    )
}

/// 요청 한 줄을 한 번짜리 Python 에 넘겨 응답 한 줄을 받음
fn to_python(line: &str, id: Option<&Value>) -> Option<String> {
    let fail = |why: String| {
        Some(rpc_error(id, -32603, &format!("stoner-mcp: Python fallback failed ({why}). Run `stoner setup` again or set STONER_PYTHON")))
    };
    let Some(mut cmd) = python::command(&["-c", PY_SCRIPT]) else {
        return fail("python not found next to stoner-mcp".into());
    };
    let child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn();
    let mut child = match child {
        Ok(c) => c,
        Err(e) => return fail(e.to_string()),
    };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(line.as_bytes());
    }
    let out = match child.wait_with_output() {
        Ok(o) => o,
        Err(e) => return fail(e.to_string()),
    };
    if !out.status.success() {
        return fail(format!("exit {}", out.status.code().unwrap_or(-1)));
    }
    // 응답은 마지막 줄 (도구가 stdout 에 다른 것을 찍어도 통신선이 깨지지 않게)
    let text = String::from_utf8_lossy(&out.stdout);
    match text.lines().rev().find(|l| !l.trim().is_empty()) {
        Some(last) => Some(last.to_string()),
        None if id.is_none() => None,
        None => fail("empty response".into()),
    }
}

/// #234: 지금 설치된 stoner-mcp(installed: opt 링크를 따른 경로)가 이 프로세스가 시작할 때의 파일(started_as: 실제 경로)과
/// 다르면 (Homebrew 업그레이드, 같은 자리에 다시 빌드, 지워짐) 설치된 버전 ('?' = 모름). 같으면 None
fn installed_instead(installed: &Path, started_as: &Path, started: SystemTime) -> Option<String> {
    let Ok(now) = std::fs::canonicalize(installed) else {
        return Some("?".into()); // 지워짐 (옛 Cellar 정리 등)
    };
    let rebuilt = std::fs::metadata(&now)
        .and_then(|m| m.modified())
        .is_ok_and(|m| m > started + Duration::from_secs(1));
    if now == started_as && !rebuilt {
        return None;
    }
    Some(cellar_version(&now).unwrap_or_else(|| "?".into()))
}

/// …/Cellar/stoner/<버전>/… 의 버전
fn cellar_version(path: &Path) -> Option<String> {
    let parts: Vec<_> = path
        .components()
        .map(|c| c.as_os_str().to_string_lossy())
        .collect();
    parts
        .windows(3)
        .find(|w| w[0] == "Cellar" && w[1] == "stoner")
        .map(|w| w[2].to_string())
}

impl Server {
    fn stale_notice(&self) -> Option<String> {
        let (exe, started_as) = self.exe.as_ref()?;
        let installed = installed_instead(&python::current_install(exe), started_as, self.started)?;
        let en = text::is_en(db::open().ok().as_ref());
        let version = env!("CARGO_PKG_VERSION");
        Some(text::text(
            "mcp.stale_server",
            en,
            &[("version", version), ("installed", &installed)],
        ))
    }
}

/// 도구 결과에 안내 한 줄을 붙임 (오류 응답이면 오류 문구 뒤에)
fn with_notice(resp: &str, notice: &str) -> String {
    let Ok(mut v) = serde_json::from_str::<Value>(resp) else {
        return resp.to_string();
    };
    if let Some(Value::Array(content)) = v.pointer_mut("/result/content") {
        content.push(json!({"type": "text", "text": notice}));
    } else if let Some(Value::String(msg)) = v.pointer_mut("/error/message") {
        msg.push_str("\n\n");
        msg.push_str(notice);
    } else {
        return resp.to_string();
    }
    py::dumps(&v)
}

fn respond(server: &Server, line: &str) -> Option<String> {
    let resp = respond_plain(server, line)?;
    let is_call = serde_json::from_str::<Value>(line)
        .ok()
        .is_some_and(|r| r.get("method").and_then(Value::as_str) == Some("tools/call"));
    // 도구 호출일 때만 판정 (그 밖의 요청마다 파일·DB 를 보지 않게)
    match is_call.then(|| server.stale_notice()).flatten() {
        Some(notice) => Some(with_notice(&resp, &notice)),
        None => Some(resp),
    }
}

fn respond_plain(server: &Server, line: &str) -> Option<String> {
    // 해석 실패도 Python 에 넘김: Python json 은 짝 없는 서로게이트(\ud800) 같은 입력도 받아들임
    let Ok(req) = serde_json::from_str::<Value>(line) else {
        return to_python(line, None);
    };
    // 객체가 아닌 JSON 줄: Python 서버는 예외로 죽지만 여기서는 오류 응답만 내고 계속함
    let Value::Object(obj) = &req else {
        return Some(rpc_error(None, -32600, "invalid request"));
    };
    let id = obj.get("id").filter(|v| !v.is_null());
    match std::panic::catch_unwind(|| server.handle(obj)) {
        Ok(Ok(Some(resp))) => Some(py::dumps(&resp)),
        Ok(Ok(None)) => None,
        Ok(Err(_)) | Err(_) => to_python(line, id),
    }
}

fn main() {
    let server = Server {
        root: db::work_root(),
        exe: std::env::current_exe()
            .ok()
            .and_then(|e| Some((std::fs::canonicalize(&e).ok()?, e)))
            .map(|(real, e)| (e, real)),
        started: SystemTime::now(),
    };
    let mut reader = std::io::stdin().lock();
    let mut stdout = std::io::stdout().lock();
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        let line = String::from_utf8_lossy(&buf);
        if py::strip(&line).is_empty() {
            continue;
        }
        if let Some(resp) = respond(&server, &line) {
            if writeln!(stdout, "{resp}")
                .and_then(|_| stdout.flush())
                .is_err()
            {
                break;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_upgraded_or_rebuilt_binary() {
        let root = std::env::temp_dir().join(format!("stoner-mcp-stale-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let old = root.join("Cellar/stoner/0.2.3/libexec/bin/stoner-mcp");
        let new = root.join("Cellar/stoner/0.2.5/libexec/bin/stoner-mcp");
        for p in [&old, &new] {
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::fs::write(p, "").unwrap();
        }
        let old = std::fs::canonicalize(&old).unwrap();
        let new = std::fs::canonicalize(&new).unwrap();
        let later = SystemTime::now() + Duration::from_secs(60);
        assert_eq!(installed_instead(&old, &old, later), None);
        assert_eq!(
            installed_instead(&new, &old, later).as_deref(),
            Some("0.2.5")
        );
        // 같은 자리에 다시 빌드 (시작 뒤 수정)
        let before = SystemTime::now() - Duration::from_secs(60);
        assert_eq!(
            installed_instead(&old, &old, before).as_deref(),
            Some("0.2.3")
        );
        // 지워짐
        assert_eq!(
            installed_instead(&root.join("gone/stoner-mcp"), &old, later).as_deref(),
            Some("?")
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn notice_goes_after_result_or_error() {
        let ok = r#"{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"a"}],"isError":true}}"#;
        let v: Value = serde_json::from_str(&with_notice(ok, "N")).unwrap();
        assert_eq!(v["result"]["content"][1]["text"], "N");
        let err = r#"{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"message":"m"}}"#;
        let v: Value = serde_json::from_str(&with_notice(err, "N")).unwrap();
        assert_eq!(v["error"]["message"], "m\n\nN");
        assert_eq!(with_notice("not json", "N"), "not json");
    }
}
