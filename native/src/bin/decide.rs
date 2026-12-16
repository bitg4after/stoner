//! `stoner hook-decide` 앞단 (hookdecide.py). stoner 가 띄운 Claude 작업 세션은 확인 창이 뜰 수 있는 도구 호출마다
//! 이 hook 을 부르는데, 대부분은 결정 없이 끝남 (bypass·auto 모드, 대상이 아닌 도구, listen 의 키·소켓 없음).
//! hookdecide.handle 이 None 을 돌려줄 것이 입력만으로 확실한 호출은 Python 을 띄우지 않고 출력 없이 끝냄.
//! 나머지(설정 규칙·DB·기다림)는 같은 프로세스 자리에 Python 을 exec 함: Esc·세션 종료 신호가 Python 에 그대로 가야
//! hookdecide 의 finally 가 기다리던 행을 닫음.
use serde_json::{Map, Value};
use std::ffi::CString;
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::io::AsRawFd;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::exit;
use stoner_native::{db, py, python};

const AGENTS: [&str; 2] = ["claude", "codex"]; // agents.AGENT_TYPES
const ENV: &str = "STONER_HOOK_DECIDE"; // hookdecide.ENV
const WAIT_MODES: [&str; 2] = ["default", "acceptEdits"]; // hookdecide.WAIT_MODES
const EDIT_TOOLS: [&str; 4] = ["Edit", "Write", "MultiEdit", "NotebookEdit"]; // hookdecide.EDIT_TOOLS
const SOCKET: &str = "hook-decide.sock";
const KEY: &str = "hook-decide.key";

/// hookdecide.handle 이 None 을 돌려줄 것이 확실하면 true. 모르면 false (Python 이 판단).
/// would_prompt 의 앞부분(권한 모드·도구 이름)과 available() 만 봄. 둘 다 부작용 없는 검사
fn surely_none(agent: &str, payload: &Value) -> bool {
    let Value::Object(p) = payload else {
        return true; // main: isinstance(payload, dict) 가 아니면 출력 없음
    };
    if agent != "claude" || p.get("hook_event_name") != Some(&Value::String("PreToolUse".into())) {
        return true;
    }
    match p.get("session_id") {
        Some(Value::String(s)) if !s.is_empty() => {}
        _ => return true,
    }
    !mode_may_prompt(p) || !tool_may_prompt(p) || !available()
}

/// `payload.get("permission_mode") or "default"` 가 WAIT_MODES 안인지
fn mode_may_prompt(p: &Map<String, Value>) -> bool {
    match p.get("permission_mode") {
        None => true,
        Some(v) if !py::truthy(v) => true,
        Some(Value::String(s)) => WAIT_MODES.contains(&s.as_str()),
        Some(_) => false, // 문자열이 아닌 참 값은 WAIT_MODES 의 어떤 문자열과도 같지 않음
    }
}

/// `str(payload.get("tool_name") or "")` 가 기다릴 수 있는 도구인지.
/// 문자열이 아닌 참 값의 str() 은 숫자·True·`[`·`{` 로 시작해 어느 도구 이름과도, `mcp__` 와도 맞지 않음
fn tool_may_prompt(p: &Map<String, Value>) -> bool {
    match p.get("tool_name") {
        Some(Value::String(t)) => {
            t == "Bash"
                || EDIT_TOOLS.contains(&t.as_str())
                || t == "WebFetch"
                || t.starts_with("mcp__")
        }
        _ => false,
    }
}

/// hookdecide.available: listen 이 만든 키(내 소유, 0600 류, 32바이트 이상)와 소켓이 있어야 기다릴 수 있음
fn available() -> bool {
    let socket = db::db_path().parent().map(|d| d.join(SOCKET));
    key_ok(&db::data_dir().join(KEY)) && socket.is_some_and(|s| s.exists())
}

fn key_ok(path: &Path) -> bool {
    let Ok(c) = CString::new(path.as_os_str().as_encoded_bytes()) else {
        return false;
    };
    // SAFETY: NUL 로 끝나는 경로, 연 fd 는 아래에서 닫음
    let fd = unsafe { libc::open(c.as_ptr(), libc::O_RDONLY | libc::O_NOFOLLOW) };
    if fd < 0 {
        return false;
    }
    // SAFETY: 방금 연 fd 의 소유를 File 로 넘김 (drop 때 닫힘)
    let mut f = unsafe { <std::fs::File as std::os::unix::io::FromRawFd>::from_raw_fd(fd) };
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: 열린 fd, st 는 쓸 수 있는 구조체
    if unsafe { libc::fstat(f.as_raw_fd(), &mut st) } != 0 {
        return false;
    }
    // SAFETY: 인자 없는 시스템 호출
    if st.st_uid != unsafe { libc::getuid() } || (st.st_mode as u32) & 0o077 != 0 {
        return false;
    }
    let mut key = Vec::with_capacity(128);
    if Read::by_ref(&mut f)
        .take(128)
        .read_to_end(&mut key)
        .is_err()
    {
        return false;
    }
    key.len() >= 32
}

/// 읽은 입력을 이름 없는 임시 파일로 stdin 에 다시 붙이고 Python hook-decide 로 바꿈 (돌아오면 실패)
fn exec_python(args: &[&str], raw: &[u8]) -> ! {
    if let Ok(mut f) = tempfile() {
        if f.write_all(raw).is_ok() && f.seek(SeekFrom::Start(0)).is_ok() {
            // SAFETY: 열린 fd 를 0 번에 복제
            if unsafe { libc::dup2(f.as_raw_fd(), 0) } == 0 {
                drop(f);
                if let Some(mut cmd) =
                    python::command(&[&["-m", "stoner.entry", "hook-decide"], args].concat())
                {
                    let _ = cmd.exec();
                }
            }
        }
    }
    exit(0) // Python 을 못 띄우면 결정 없음 (평소 확인 창)
}

fn tempfile() -> std::io::Result<std::fs::File> {
    let dir = std::env::temp_dir();
    for n in 0..16u32 {
        let path = dir.join(format!("stoner-decide-{}-{n}", std::process::id()));
        match std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&path)
        {
            Ok(f) => {
                let _ = std::fs::remove_file(&path);
                return Ok(f);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        }
    }
    Err(std::io::ErrorKind::AlreadyExists.into())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let agent = match args.as_slice() {
        [a] if AGENTS.contains(a) => *a,
        _ => exec_python(&args, b""), // 인자 오류는 Python argparse 가 같은 말로 냄
    };
    if db::env_nonempty("STONER_NO_RECORD").is_some()
        || std::env::var(ENV).ok().as_deref() != Some("1")
    {
        exit(0);
    }
    let mut raw = Vec::new();
    let _ = std::io::stdin().read_to_end(&mut raw);
    // main: json.loads(stdin or "{}") — 빈 입력은 {} (결정 없음). 못 읽는 입력은 Python 이 사건으로 남김
    if raw.is_empty() {
        exit(0);
    }
    match serde_json::from_slice::<Value>(&raw) {
        Ok(v) if surely_none(agent, &v) => exit(0),
        _ => exec_python(&[agent], &raw),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn obj(v: Value) -> Map<String, Value> {
        v.as_object().unwrap().clone()
    }

    #[test]
    fn modes_follow_python_or_default() {
        for (v, want) in [
            (json!({}), true),
            (json!({"permission_mode": null}), true),
            (json!({"permission_mode": ""}), true),
            (json!({"permission_mode": 0}), true),
            (json!({"permission_mode": []}), true),
            (json!({"permission_mode": "default"}), true),
            (json!({"permission_mode": "acceptEdits"}), true),
            (json!({"permission_mode": "bypassPermissions"}), false),
            (json!({"permission_mode": "auto"}), false),
            (json!({"permission_mode": "plan"}), false),
            (json!({"permission_mode": 1}), false),
            (json!({"permission_mode": ["default"]}), false),
        ] {
            assert_eq!(mode_may_prompt(&obj(v.clone())), want, "{v}");
        }
    }

    #[test]
    fn tools_follow_python_str() {
        for (v, want) in [
            (json!({"tool_name": "Bash"}), true),
            (json!({"tool_name": "Write"}), true),
            (json!({"tool_name": "WebFetch"}), true),
            (json!({"tool_name": "mcp__x__y"}), true),
            (json!({"tool_name": "Read"}), false),
            (json!({"tool_name": "bash"}), false),
            (json!({"tool_name": ["Bash"]}), false),
            (json!({"tool_name": null}), false),
            (json!({}), false),
        ] {
            assert_eq!(tool_may_prompt(&obj(v.clone())), want, "{v}");
        }
    }
}
