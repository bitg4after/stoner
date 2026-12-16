//! Python 구현으로 넘기기. stoner 가 설치된 Python 은 이 바이너리와 같은 bin 폴더(sys.prefix/bin)의 python.
//! PATH 의 python3 은 stoner 가 없는 다른 환경일 수 있어서 쓰지 않음.
use std::path::{Path, PathBuf};
use std::process::Command;

/// STONER_PYTHON(시험·특수 설치용) > 지금 설치의 같은 bin 폴더 python. 못 찾으면 None
pub fn interpreter() -> Option<PathBuf> {
    if let Some(p) = crate::db::env_nonempty("STONER_PYTHON") {
        return Some(PathBuf::from(p));
    }
    let exe = std::env::current_exe().ok()?;
    // Homebrew links `bin/stoner` to `libexec/bin/stoner-cli`, and macOS reports the link path that was run.
    // Look next to the resolved binary first, so a `python` beside the link (another environment) is never used.
    if let Some(found) = std::fs::canonicalize(&exe)
        .ok()
        .filter(|path| *path != exe)
        .and_then(|resolved| sibling_python(&resolved))
    {
        return Some(found);
    }
    sibling_python(&exe)
}

fn sibling_python(exe: &Path) -> Option<PathBuf> {
    let sibling = current_install(exe).parent()?.join("python");
    if sibling.exists() {
        return Some(sibling);
    }
    let own = exe.parent()?.join("python");
    own.exists().then_some(own)
}

/// #234: 이 실행 파일의 '지금 설치' 경로. Homebrew 는 venv 에 버전 없는 opt 경로를 적어 둠 (libexec/.stoner-homebrew).
/// 업그레이드 전 Cellar(…/Cellar/stoner/0.2.3/libexec/bin)에서 뜬 서버가 그 옆 python 을 쓰면 옛 버전 코드를 계속
/// 불러옴(새 도구 import 실패) → opt/stoner/libexec/bin/<같은 이름> 으로 바꿈. Homebrew 가 아니면 그대로
pub fn current_install(exe: &Path) -> PathBuf {
    brew_current(exe)
        .filter(|p| p.exists())
        .unwrap_or_else(|| exe.to_path_buf())
}

fn brew_current(exe: &Path) -> Option<PathBuf> {
    let name = exe.file_name()?;
    let libexec = exe.parent()?.parent()?;
    let prefix = std::fs::read_to_string(libexec.join(".stoner-homebrew")).ok()?;
    let prefix = PathBuf::from(prefix.trim());
    prefix
        .is_absolute()
        .then(|| prefix.join("libexec/bin").join(name))
}

/// `python -I <args>`. -I: 작업 폴더·PYTHONPATH 의 다른 stoner 가 가려 쓰이지 않게 (site-packages 의 -e 설치는 그대로 읽음)
pub fn command(args: &[&str]) -> Option<Command> {
    let mut cmd = Command::new(interpreter()?);
    cmd.arg("-I").args(args);
    Some(cmd)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("stoner-python-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        d
    }

    fn venv(root: &Path, rel: &str, opt: Option<&Path>) -> PathBuf {
        let bin = root.join(rel);
        fs::create_dir_all(&bin).unwrap();
        fs::write(bin.join("python"), "").unwrap();
        fs::write(bin.join("stoner-mcp"), "").unwrap();
        if let Some(opt) = opt {
            fs::write(
                bin.parent().unwrap().join(".stoner-homebrew"),
                format!("{}\n", opt.display()),
            )
            .unwrap();
        }
        bin.join("stoner-mcp")
    }

    #[test]
    fn old_cellar_maps_to_unversioned_opt() {
        let root = tmp("upgrade");
        let opt = root.join("opt/stoner");
        let old = venv(&root, "Cellar/stoner/0.2.3/libexec/bin", Some(&opt));
        let new = venv(&root, "Cellar/stoner/0.2.5/libexec/bin", Some(&opt));
        fs::create_dir_all(root.join("opt")).unwrap();
        std::os::unix::fs::symlink(root.join("Cellar/stoner/0.2.5"), &opt).unwrap();
        let current = opt.join("libexec/bin/stoner-mcp");
        assert_eq!(current_install(&old), current);
        assert_eq!(current_install(&new), current);
        assert_eq!(current_install(&current), current);
        assert_eq!(
            fs::canonicalize(current.parent().unwrap().join("python")).unwrap(),
            fs::canonicalize(new.parent().unwrap().join("python")).unwrap()
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn non_brew_or_missing_opt_stays() {
        let root = tmp("plain");
        let plain = venv(&root, "venv/bin", None);
        assert_eq!(current_install(&plain), plain);
        // opt 경로가 없어짐 (brew uninstall 등) → 자기 자리
        let orphan = venv(
            &root,
            "Cellar/stoner/0.2.3/libexec/bin",
            Some(&root.join("missing")),
        );
        assert_eq!(current_install(&orphan), orphan);
        let _ = fs::remove_dir_all(&root);
    }
}
