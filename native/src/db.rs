//! store.py 의 경로 규칙과 DB 열기. 스키마는 만들지 않음 (Python store.connect 가 관리).
use crate::py;
use crate::Delegate;
use rusqlite::{Connection, OpenFlags, OptionalExtension};
use std::path::{Path, PathBuf};
use std::time::Duration;

/// 빌드할 때 Python 이 store.SCHEMA_VERSION 을 넣음 (scanner.NATIVE). DB user_version 이 이 값과 다르면
/// Python 이 먼저 마이그레이션해야 하므로 처리를 넘김. 값 없이 빌드한 개발용 바이너리는 user_version 0(스키마 없음)만 넘김
pub const SCHEMA_VERSION: Option<&str> = option_env!("STONER_SCHEMA_VERSION");

pub fn env_nonempty(key: &str) -> Option<String> {
    std::env::var(key).ok().filter(|v| !v.is_empty())
}

pub const HOME_MARKER: &str = ".stoner-home";

fn brew_data_path(key: &str) -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let prefix = exe.parent()?.parent()?;
    if !prefix.join(".stoner-homebrew").is_file() {
        return None;
    }
    let file = PathBuf::from(py::home()).join(".stoner/homebrew-paths.json");
    let paths: serde_json::Value = serde_json::from_slice(&std::fs::read(file).ok()?).ok()?;
    let path = PathBuf::from(paths.get(key)?.as_str()?);
    path.is_absolute().then_some(path)
}

/// store.stoner_home: STONER_HOME > 실행 파일이 <home>/venv/bin 에 있고 <home>/.stoner-home 이 있으면 그곳 > ~/.stoner.
/// Python 은 sys.prefix(<home>/venv) 의 상위 폴더로 찾음. 이 바이너리는 sys.prefix/bin 에 설치되므로 같은 곳을 가리킴
pub fn stoner_home() -> PathBuf {
    if let Some(h) = env_nonempty("STONER_HOME") {
        return PathBuf::from(py::PPath::parse(&py::expanduser(&h)).to_s());
    }
    if let Some(home) = std::env::current_exe()
        .ok()
        .as_deref()
        .and_then(Path::parent)
        .and_then(Path::parent)
        .and_then(Path::parent)
    {
        if home.join(HOME_MARKER).exists() {
            return home.to_path_buf();
        }
    }
    brew_data_path("STONER_HOME").unwrap_or_else(|| PathBuf::from(py::home()).join(".stoner"))
}

/// store.data_dir: 예전 위치(~/.local/share/stoner)에만 데이터가 있으면 그곳
pub fn data_dir() -> PathBuf {
    let new = stoner_home().join("data");
    let legacy = PathBuf::from(py::home()).join(".local/share/stoner");
    if !new.exists() && legacy.is_dir() {
        return legacy;
    }
    new
}

pub fn db_path() -> PathBuf {
    env_nonempty("STONER_DB")
        .map(PathBuf::from)
        .or_else(|| brew_data_path("STONER_DB"))
        .unwrap_or_else(|| data_dir().join("stoner.db"))
}

fn open_existing() -> Result<Connection, Delegate> {
    let path = db_path();
    if !path.exists() {
        return crate::delegate("DB 없음");
    }
    let conn = Connection::open_with_flags(
        &path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_secs(3))?;
    Ok(conn)
}

/// 이미 있고 스키마가 맞는 DB 만 엶. 아니면 Delegate (Python 이 만들거나 마이그레이션). busy_timeout 3초·WAL 은 Python 과 같음
pub fn open() -> Result<Connection, Delegate> {
    let conn = open_existing()?;
    let version: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    let ok = match SCHEMA_VERSION {
        Some(v) => v.parse::<i64>().ok() == Some(version),
        None => version != 0,
    };
    if !ok {
        return crate::delegate("스키마 버전 다름");
    }
    conn.query_row("PRAGMA journal_mode=WAL", [], |_| Ok(()))?;
    Ok(conn)
}

pub fn get_setting(conn: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
    conn.query_row("SELECT value FROM setting WHERE key = ?", [key], |r| {
        r.get(0)
    })
    .optional()
}

const COMMON_ROOTS: [&str; 11] = [
    "~/code",
    "~/src",
    "~/Projects",
    "~/projects",
    "~/workspace",
    "~/dev",
    "~/Developer",
    "~/repos",
    "~/git",
    "~/PycharmProjects",
    "~/IdeaProjects",
];

/// store.work_root: STONER_ROOT > 설정 root > 흔한 작업 폴더 > 홈
pub fn work_root() -> String {
    let mut root = env_nonempty("STONER_ROOT").unwrap_or_default();
    if root.is_empty() && db_path().exists() {
        // 스키마 버전이 달라도 setting 표는 예전부터 있어서 읽음 (Python 은 마이그레이션 후 같은 값을 읽음)
        if let Ok(conn) = open_existing() {
            root = get_setting(&conn, "root")
                .ok()
                .flatten()
                .unwrap_or_default();
        }
    }
    if !root.is_empty() {
        return py::PPath::parse(&py::expanduser(&root)).to_s();
    }
    for d in COMMON_ROOTS {
        let p = py::expanduser(d);
        if Path::new(&p).is_dir() {
            return py::PPath::parse(&p).to_s();
        }
    }
    py::PPath::parse(&py::home()).to_s()
}

pub fn session_exists(conn: &Connection, sid: &str) -> rusqlite::Result<bool> {
    Ok(conn
        .query_row(
            "SELECT 1 FROM agent_session WHERE session_id = ?",
            [sid],
            |_| Ok(()),
        )
        .optional()?
        .is_some())
}

/// store.resolve_session: 합쳐진 옛 세션 ID 면 지금 이어지는 세션 ID 로
pub fn resolve_session(conn: &Connection, sid: &str) -> rusqlite::Result<String> {
    let mut seen = vec![sid.to_string()];
    let mut cur = sid.to_string();
    loop {
        let next: Option<Option<String>> = conn
            .query_row(
                "SELECT continued_in FROM agent_session WHERE session_id = ?",
                [&cur],
                |r| r.get(0),
            )
            .optional()?;
        match next.flatten() {
            Some(n) if !n.is_empty() && !seen.contains(&n) => {
                seen.push(n.clone());
                cur = n;
            }
            _ => return Ok(cur),
        }
    }
}

/// store._alive: os.kill(pid, 0) — 권한 없음(EPERM)도 살아 있음
pub fn alive(pid: Option<i64>) -> bool {
    let Some(pid) = pid.filter(|p| *p != 0) else {
        return false;
    };
    let Ok(pid) = libc::pid_t::try_from(pid) else {
        return false;
    };
    // SAFETY: 신호 0 은 존재 확인만 함
    if unsafe { libc::kill(pid, 0) } == 0 {
        return true;
    }
    std::io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)
}
