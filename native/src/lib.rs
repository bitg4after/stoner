//! stoner hook·hook-wait·MCP 서버의 Rust 구현이 같이 쓰는 부분.
//!
//! 정본 동작은 Python(src/stoner)이고 이 crate 는 자주 도는 경로만 같은 결과로 처리함.
//! 처리 못 하는 경우(DB 없음·스키마 버전 다름·예상 밖 입력·오류 경로)는 같은 venv 의 Python 으로 넘김 (python.rs).
//! 문구·MCP 도구 정의는 src/stoner/shared/*.json 을 빌드 때 넣어서 Python 과 같은 정본을 씀 (text.rs).
pub mod db;
pub mod mailbox;
pub mod memo;
pub mod cli_fast;
pub mod py;
pub mod python;
pub mod text;

/// 처리를 Python 에 넘겨야 함. 이유는 디버깅용 (출력하지 않음)
#[derive(Debug)]
pub struct Delegate(pub String);

impl From<rusqlite::Error> for Delegate {
    fn from(e: rusqlite::Error) -> Delegate {
        Delegate(format!("sqlite: {e}"))
    }
}

pub fn delegate<T>(why: &str) -> Result<T, Delegate> {
    Err(Delegate(why.to_string()))
}

pub fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}

/// secrets.token_hex(4)
pub fn token_hex4() -> String {
    use std::io::Read;
    let mut b = [0u8; 4];
    if std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut b))
        .is_err()
    {
        let n = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.subsec_nanos())
            ^ std::process::id();
        b = n.to_le_bytes();
    }
    b.iter().map(|x| format!("{x:02x}")).collect()
}
