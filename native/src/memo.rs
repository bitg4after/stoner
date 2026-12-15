//! Shared native representation and formatter for ordinary memos.
use crate::{py, text, Delegate};
use rusqlite::{Connection, OptionalExtension};

type R<T> = Result<T, Delegate>;

pub struct Memo {
    id: i64,
    body: String,
    unit: Option<String>,
    created_at: f64,
    done_at: Option<f64>,
    /// memo.Memo.special: 종류·근거·기한·사용자용 표시가 있거나 머리표로 시작 → 줄 모양·검사가 달라서 Python 에 넘김
    pub special: bool,
}

pub const MEMO_COLUMNS: &str =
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

pub fn tagged(body: &str) -> bool {
    let head = py::strip(body);
    MEMO_TAGS.iter().any(|t| head.starts_with(t))
}

pub fn memo_row(r: &rusqlite::Row) -> rusqlite::Result<Memo> {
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

pub fn memo_get(conn: &Connection, id: i64) -> R<Option<Memo>> {
    Ok(conn
        .query_row(
            &format!("SELECT {MEMO_COLUMNS} FROM memo WHERE id = ?"),
            [id],
            memo_row,
        )
        .optional()?)
}

/// memo._unit_for: cwd 가 속한 가장 깊은 worktree 의 (작업 단위, 경로). 기준 checkout 은 작업 단위로 안 봄
pub fn unit_for(conn: &Connection, cwd: &str) -> R<(Option<String>, Option<String>)> {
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
pub const MEMO_TITLE_PREVIEW_LIMIT: usize = 80;

pub fn memo_line(m: &Memo, now: f64, root: &str, en: bool) -> String {
    line(m, now, root, en, false)
}

pub fn cli_line(m: &Memo, now: f64, root: &str, en: bool) -> String {
    line(m, now, root, en, true)
}

fn line(m: &Memo, now: f64, root: &str, en: bool, strip_unit: bool) -> String {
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
    let title = if strip_unit && m.unit.as_deref().is_some_and(|unit| !unit.is_empty()) {
        let prefix = format!("[{unit}]");
        title
            .strip_prefix(&prefix)
            .map(|title| title.trim_start_matches(py::isspace).to_owned())
            .unwrap_or(title)
    } else {
        title
    };
    let note = if lines.len() > 1 {
        let n = (lines.len() - 1).to_string();
        format!(
            "  ({})",
            text::text("mcp.memo_more_lines", en, &[("n", &n)])
        )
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
