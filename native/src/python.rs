//! Python 구현으로 넘기기. stoner 가 설치된 Python 은 이 바이너리와 같은 bin 폴더(sys.prefix/bin)의 python.
//! PATH 의 python3 은 stoner 가 없는 다른 환경일 수 있어서 쓰지 않음.
use std::path::PathBuf;
use std::process::Command;

/// STONER_PYTHON(시험·특수 설치용) > 실행 파일 옆의 python. 못 찾으면 None
pub fn interpreter() -> Option<PathBuf> {
    if let Some(p) = crate::db::env_nonempty("STONER_PYTHON") {
        return Some(PathBuf::from(p));
    }
    let sibling = std::env::current_exe().ok()?.parent()?.join("python");
    sibling.exists().then_some(sibling)
}

/// `python -I <args>`. -I: 작업 폴더·PYTHONPATH 의 다른 stoner 가 가려 쓰이지 않게 (site-packages 의 -e 설치는 그대로 읽음)
pub fn command(args: &[&str]) -> Option<Command> {
    let mut cmd = Command::new(interpreter()?);
    cmd.arg("-I").args(args);
    Some(cmd)
}
