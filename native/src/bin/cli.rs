//! Command-line entry point. Homebrew installs it as `stoner`. Python owns argument forms and commands that have not
//! been ported: those run the installed Python entry point with the same arguments.
use rusqlite::{Connection, Row};
use std::collections::HashMap;
use std::ffi::OsString;
use std::fs::File;
use std::io::{self, IsTerminal, Read, Write};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command as ProcessCommand, ExitCode};
use stoner_native::{cli_fast, db, delegate, mailbox, now, py, python, text, Delegate};

enum Command<'a> {
    Ack {
        id: &'a str,
        session: String,
    },
    Inbox {
        session: Option<String>,
    },
    StatefulAck {
        id: &'a str,
        session: String,
        state: &'a str,
    },
    MemoList,
    MemoAdd {
        title: &'a str,
        body: &'a str,
    },
    StatusBoard,
    Send {
        body: &'a str,
        to: &'a str,
        from: &'a str,
    },
}

fn session_from_env() -> Option<String> {
    db::env_nonempty("CLAUDE_CODE_SESSION_ID")
}

fn positional(value: &str) -> bool {
    !value.is_empty() && !value.starts_with('-')
}

fn handoff_state(state: &str) -> bool {
    matches!(
        state,
        "accepted" | "working" | "completed" | "failed" | "declined"
    )
}

fn parse<'a>(args: &'a [&str]) -> Option<Command<'a>> {
    match *args {
        ["ack", id, "--session", session] | ["ack", "--session", session, id]
            if positional(id) && positional(session) =>
        {
            Some(Command::Ack {
                id,
                session: session.to_string(),
            })
        }
        ["ack", id] if positional(id) => Some(Command::Ack {
            id,
            session: session_from_env()?,
        }),
        ["ack", id, "--session", session, "--state", state]
        | ["ack", id, "--state", state, "--session", session]
            if positional(id) && positional(session) && handoff_state(state) =>
        {
            Some(Command::StatefulAck {
                id,
                session: session.to_string(),
                state,
            })
        }
        ["ack", id, "--state", state] if positional(id) && handoff_state(state) => {
            Some(Command::StatefulAck {
                id,
                session: session_from_env()?,
                state,
            })
        }
        ["memo"] => Some(Command::MemoList),
        ["memo", "--title", title, body] if positional(title) && positional(body) => {
            Some(Command::MemoAdd { title, body })
        }
        ["status", "--board"] => Some(Command::StatusBoard),
        ["send", body, "--to", to, "--from", sender]
        | ["send", body, "--from", sender, "--to", to]
            if !body.starts_with('-') && positional(sender) =>
        {
            Some(Command::Send {
                body,
                to,
                from: sender,
            })
        }
        ["send", body, "--to", to] if !body.starts_with('-') => Some(Command::Send {
            body,
            to,
            from: "user",
        }),
        ["send", body] if !body.starts_with('-') => Some(Command::Send {
            body,
            to: "broadcast",
            from: "user",
        }),
        ["inbox", "--session", session] if positional(session) => Some(Command::Inbox {
            session: Some(session.to_string()),
        }),
        ["inbox"] => Some(Command::Inbox {
            session: Some(session_from_env()?),
        }),
        ["inbox", "--all"] => Some(Command::Inbox { session: None }),
        _ => None,
    }
}

struct Message {
    id: String,
    kind: String,
    sender: String,
    to_type: String,
    to_value: Option<String>,
    ticket: Option<String>,
    subject: Option<String>,
    body: String,
    refs: Option<String>,
    state: String,
    created: f64,
    tags: Option<String>,
    acked: bool,
}

impl Message {
    fn from_row(row: &Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: row.get(0)?,
            kind: row.get(1)?,
            sender: row.get(2)?,
            to_type: row.get(3)?,
            to_value: row.get(4)?,
            ticket: row.get(5)?,
            subject: row.get(6)?,
            body: row.get(7)?,
            refs: row.get(8)?,
            state: row.get(9)?,
            created: row.get(10)?,
            tags: row.get(11)?,
            acked: row
                .get::<_, Option<f64>>(12)?
                .is_some_and(|value| value != 0.0),
        })
    }

    fn rank(&self) -> u8 {
        if self.acked {
            2
        } else if self.sender.starts_with("external:") {
            0
        } else {
            1
        }
    }

    fn fold_key(&self) -> (&str, &str, bool) {
        let title = self
            .subject
            .as_deref()
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| self.body.split('\n').next().unwrap_or_default());
        (&self.sender, title, self.acked)
    }
}

const COLUMNS: &str = "m.id,m.kind,m.sender,m.to_type,m.to_value,m.ticket_key,m.subject,m.body,m.refs,m.state,m.created_at,m.tags";
const ORDER: &str = "WHERE m.created_at > 0 ORDER BY m.created_at DESC, m.rowid LIMIT 50";

fn inbox(conn: &Connection, session: Option<&str>, en: bool) -> Result<String, Delegate> {
    let (sql, binds) = if let Some(session) = session {
        (
            format!(
                "SELECT {COLUMNS}, d.acked_at FROM message m JOIN delivery d \
                  ON d.message_id=m.id AND d.session_id=? {ORDER}"
            ),
            vec![session],
        )
    } else {
        (
            format!("SELECT {COLUMNS}, NULL FROM message m {ORDER}"),
            vec![],
        )
    };
    let mut query = conn.prepare(&sql)?;
    let mut messages = query
        .query_map(rusqlite::params_from_iter(binds), Message::from_row)?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    if session.is_some() {
        messages.sort_by_key(Message::rank);
    }
    let mut seen = HashMap::new();
    let mut visible: Vec<(&Message, Vec<&str>)> = Vec::new();
    for message in &messages {
        // Python decodes every fetched row before deduplication.
        mailbox::parse_refs(message.refs.clone())?;
        mailbox::parse_refs(message.tags.clone())?;
        if session.is_some() && message.kind == "event" {
            let index = visible.len();
            let first: &mut usize = seen.entry(message.fold_key()).or_insert(index);
            if *first != index {
                visible[*first].1.push(&message.id);
                continue;
            }
        }
        visible.push((message, Vec::new()));
    }
    let mut lines = Vec::new();
    for (message, folded) in &visible {
        render_message(conn, message, folded, session.is_none(), en, &mut lines)?;
    }
    if let Some(sid) = session {
        if visible.iter().any(|(m, _)| m.kind == "handoff") && mailbox::needs_policy(conn, sid)? {
            return delegate("autonomy");
        }
        let heads = visible
            .iter()
            .map(|(message, _)| mailbox::HandoffRef {
                id: &message.id,
                kind: &message.kind,
                sender: &message.sender,
                state: &message.state,
            })
            .collect::<Vec<_>>();
        lines.extend(mailbox::handoff_lines(conn, &heads, en)?);
    }
    if lines.is_empty() {
        Ok(String::new())
    } else {
        Ok(lines.join("\n") + "\n")
    }
}

fn render_message(
    conn: &Connection,
    message: &Message,
    folded: &[&str],
    all: bool,
    en: bool,
    lines: &mut Vec<String>,
) -> Result<(), Delegate> {
    let Message {
        id,
        kind,
        sender,
        to_type,
        to_value,
        ticket,
        subject,
        body,
        refs,
        state,
        created,
        tags,
        acked,
    } = message;
    let when = local_timestamp(*created)?;
    let status = text::text(
        if all {
            "cli.inbox_all"
        } else if *acked {
            "mcp.read"
        } else {
            "mcp.unread"
        },
        en,
        &[],
    );
    let target = match to_value.as_deref().filter(|value| !value.is_empty()) {
        Some(value) => format!("{to_type}:{value}"),
        None => to_type.clone(),
    };
    let source = mailbox::source_mark(conn, kind, sender, id, en)?;
    let shown_sender = if sender.starts_with("external:") {
        sender.clone()
    } else {
        sender.chars().take(8).collect()
    };
    let mut header = format!(
        "#{id} {when} [{kind}/{state}] {status:<4} {} → {}",
        mailbox::display_sender(&shown_sender),
        py::splitlines(&target).join(" ")
    );
    if let Some(mark) = source {
        header.push_str(&format!(" · {mark}"));
    }
    let refs = mailbox::parse_refs(refs.clone())?;
    if let Some((mark, original)) = mailbox::user_mark(conn, kind, sender, &refs, en)? {
        header.push_str(&mark);
        header.push('\n');
        header.push_str(&original);
    }
    lines.push(header);
    lines.extend(mailbox::metadata_lines(
        ticket.as_deref(),
        subject.as_deref(),
        &mailbox::parse_refs(tags.clone())?,
    ));
    let body_lines = py::splitlines(body);
    if body_lines.is_empty() {
        lines.push("    ".into());
    }
    for line in body_lines.into_iter().take(3) {
        lines.push(format!("    {line}"));
        if !(line.starts_with('[') && line.trim_end_matches(py::isspace).ends_with(']')) {
            break;
        }
    }
    if kind == "reply" {
        lines.extend(mailbox::choice_lines(conn, id, en)?);
    }
    lines.extend(mailbox::assignment_line(conn, kind, id, en)?);
    lines.extend(mailbox::scope_line(conn, kind, sender, id, en)?);
    if !folded.is_empty() {
        let ids = folded
            .iter()
            .take(10)
            .map(|id| format!("#{id}"))
            .collect::<Vec<_>>()
            .join(" ");
        let count = folded.len();
        let line = text::text(
            "cli.inbox_folded",
            en,
            &[("n", &count.to_string()), ("ids", &ids)],
        );
        let ellipsis = if count > 10 { " …" } else { "" };
        lines.push(format!("    {line}{ellipsis}"));
    }
    Ok(())
}

fn local_timestamp(seconds: f64) -> Result<String, Delegate> {
    if !seconds.is_finite() || seconds >= libc::time_t::MAX as f64 {
        return delegate("timestamp out of range");
    }
    let value = seconds as libc::time_t;
    let mut tm = std::mem::MaybeUninit::<libc::tm>::uninit();
    // SAFETY: localtime_r reads the supplied time_t and initializes the caller-owned tm on success.
    let tm = unsafe {
        if libc::localtime_r(&value, tm.as_mut_ptr()).is_null() {
            return delegate("localtime failed");
        }
        tm.assume_init()
    };
    Ok(format!(
        "{:02}-{:02} {:02}:{:02}",
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min
    ))
}

fn run(command: Command<'_>) -> Result<String, Delegate> {
    if db::SCHEMA_VERSION.is_none() {
        return delegate("set STONER_SCHEMA_VERSION at build time");
    }
    let conn = db::open()?;
    if db::get_setting(&conn, "health_v1_started")?.is_none() {
        return delegate("Python must initialize health");
    }
    let en = text::is_en(Some(&conn));
    match command {
        Command::Ack { id, session } => {
            let output = text::text("mcp.acked", en, &[("id", id)]) + "\n";
            mailbox::ack_stateless(&conn, id, &session, now())?;
            Ok(output)
        }
        Command::Inbox { session } => inbox(&conn, session.as_deref(), en),
        Command::StatefulAck { id, session, state } => {
            cli_fast::ack(&conn, id, &session, state, now(), en)
        }
        Command::MemoList => cli_fast::memos(&conn, now(), en),
        Command::MemoAdd { title, body } => {
            cli_fast::memo_add(&conn, title, body, session_from_env(), now(), en)
        }
        // Python prints the post-upgrade changelog note before a terminal status.
        Command::StatusBoard if io::stdout().is_terminal() => delegate("terminal status"),
        Command::StatusBoard => cli_fast::status_board(&conn, now(), en),
        Command::Send { body, to, from } => cli_fast::send(&conn, body, to, from, now(), en),
    }
}

/// The console script that pip installed beside the interpreter. Running it keeps `sys.argv[0]` an executable
/// `stoner` path, which the listener's upgrade check and the periodic check rely on.
fn console_script(python: &Path) -> Option<PathBuf> {
    let script = python.parent()?.join("stoner");
    let mut head = [0u8; 2];
    let mut file = File::open(&script).ok()?;
    (file.read_exact(&mut head).is_ok() && &head == b"#!").then_some(script)
}

fn fallback(args: &[OsString]) -> ExitCode {
    let Some(interpreter) = python::interpreter() else {
        eprintln!(
            "stoner-cli: Python unavailable. Set STONER_PYTHON to the Stoner Python interpreter."
        );
        return ExitCode::FAILURE;
    };
    let mut python = match console_script(&interpreter) {
        // Same as the script's own shebang line: no -I, so the environment matches a direct Python install.
        Some(script) => {
            let mut command = ProcessCommand::new(&interpreter);
            command.arg(script);
            command
        }
        None => {
            let mut command = ProcessCommand::new(&interpreter);
            command.args(["-I", "-m", "stoner.entry"]);
            command
        }
    };
    let error = python.args(args).exec();
    eprintln!("stoner-cli: {error}");
    ExitCode::FAILURE
}

fn main() -> ExitCode {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    let utf8 = args
        .iter()
        .map(|arg| arg.to_str())
        .collect::<Option<Vec<_>>>();
    if let Some(command) = utf8.as_deref().and_then(parse) {
        if let Ok(output) = run(command) {
            return match io::stdout().lock().write_all(output.as_bytes()) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("stoner-cli: {error}");
                    ExitCode::FAILURE
                }
            };
        }
    }
    fallback(&args)
}
