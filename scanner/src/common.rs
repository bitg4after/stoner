//! libgit2 를 쓰지 않는 부분: 레포 탐색, 기준 checkout 선정, ignored 항목 판정. git_scan.py 와 같은 규칙을 유지해야 함.
use serde::Serialize;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

pub const REGENERABLE_IGNORED: &[&str] = &[
    ".venv",
    "venv",
    "__pycache__",
    ".direnv",
    "node_modules",
    ".idea",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "target",
    "dist",
    "build",
    ".DS_Store",
    ".tox",
    "site",
    ".cache",
    ".terraform",
    "htmlcov",
    ".coverage",
];
pub const BASE_BRANCHES: &[&str] = &["prod", "main", "master", "dev", "develop"];
pub const MAX_COPY_CHECK_FILES: usize = 200;
const SCAN_DEPTH: u32 = 3;
const SKIP_DIRS: &[&str] = &[
    "node_modules",
    "Library",
    "Applications",
    "site-packages",
    "__pycache__",
];

/// 필드 이름·순서는 Python Worktree dataclass 와 같음 (path·common_dir 는 문자열로 내보냄)
#[derive(Serialize, Clone, Default)]
pub struct Worktree {
    pub repo: String,
    pub path: String,
    pub branch: Option<String>,
    pub head: Option<String>,
    pub common_dir: Option<String>,
    pub detached: bool,
    pub prunable: bool,
    pub is_main: bool,
    pub dirty: bool,
    pub unpushed: u64,
    pub kept_ignored: Vec<String>,
    pub unpushed_landed: bool,
    pub has_submodules: bool,
    pub submodules_clean: bool,
    pub last_commit_at: Option<i64>,
}

pub fn repo_name(common: &Path) -> String {
    let n = common.file_name().and_then(|s| s.to_str()).unwrap_or("");
    let target = if n == ".bare" || n == ".git" {
        common.parent().unwrap_or(common)
    } else {
        common
    };
    target
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_string()
}

/// `git rev-parse --path-format=absolute --git-common-dir` 대체. 프로세스를 띄우지 않고 파일만 읽음.
fn common_dir_fs(c: &Path) -> Option<PathBuf> {
    let g = c.join(".git");
    let gitdir = if fs::metadata(&g).ok()?.is_dir() {
        g
    } else {
        let s = fs::read_to_string(&g).ok()?;
        let rest = s
            .lines()
            .next()?
            .strip_prefix("gitdir:")?
            .trim()
            .to_string();
        let p = c.join(rest); // 절대 경로면 join 이 그대로 대체함
        if !p.is_dir() {
            return None;
        }
        p
    };
    let common = match fs::read_to_string(gitdir.join("commondir")) {
        Ok(s) => gitdir.join(s.trim()),
        Err(_) => gitdir,
    };
    fs::canonicalize(common).ok()
}

/// (git common dir, 대표 경로) 목록. 같은 레포는 먼저 발견된 경로 하나로 묶고 발견 순서를 유지함.
/// 탐색 규칙은 git_scan.discover_repos 와 같음: 깊이 3, 숨김·SKIP_DIRS·심볼릭 링크 제외,
/// .git 이 있는 폴더는 레포로 보고 더 내려가지 않음, root 자체가 레포면 그것만(홈 폴더 제외).
pub fn discover_repos(root: &Path) -> Vec<(PathBuf, PathBuf)> {
    let home = std::env::var_os("HOME").map(PathBuf::from);
    if root.join(".git").exists() && Some(root.to_path_buf()) != home {
        return common_dir_fs(root)
            .map(|c| vec![(c, root.to_path_buf())])
            .unwrap_or_default();
    }
    fn walk(d: &Path, left: u32, out: &mut Vec<(PathBuf, PathBuf)>, seen: &mut HashSet<PathBuf>) {
        let Ok(rd) = fs::read_dir(d) else { return };
        let mut children: Vec<PathBuf> = rd.filter_map(|e| e.ok().map(|e| e.path())).collect();
        children.sort();
        for c in children {
            let name = c.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if name.starts_with('.') || SKIP_DIRS.contains(&name) || !c.is_dir() {
                continue;
            }
            if fs::symlink_metadata(&c)
                .map(|m| m.file_type().is_symlink())
                .unwrap_or(true)
            {
                continue;
            }
            if c.join(".git").exists() {
                if let Some(common) = common_dir_fs(&c) {
                    if seen.insert(common.clone()) {
                        out.push((common, c));
                    }
                }
                continue;
            }
            if left > 1 {
                walk(&c, left - 1, out, seen);
            }
        }
    }
    let (mut out, mut seen) = (vec![], HashSet::new());
    walk(root, SCAN_DEPTH, &mut out, &mut seen);
    out
}

pub fn reference_checkout(wts: &[Worktree]) -> Option<PathBuf> {
    if let Some(w) = wts.iter().find(|w| w.is_main && !w.prunable) {
        return Some(PathBuf::from(&w.path));
    }
    BASE_BRANCHES
        .iter()
        .find_map(|name| {
            wts.iter()
                .find(|w| w.branch.as_deref() == Some(name) && !w.prunable)
        })
        .map(|w| PathBuf::from(&w.path))
}

/// Python 은 sha256 비교지만 바이트 비교와 결과가 같음
fn same_file(a: &Path, b: &Path) -> bool {
    let (Ok(ma), Ok(mb)) = (fs::metadata(a), fs::metadata(b)) else {
        return false;
    };
    if !mb.is_file() || ma.len() != mb.len() {
        return false;
    }
    matches!((fs::read(a), fs::read(b)), (Ok(x), Ok(y)) if x == y)
}

/// Python rglob("*") 와 같게 하위 디렉터리 symlink 는 따라가지 않고, 파일(symlink 대상 포함)만 모음. limit 초과 시 중단.
fn collect_files(dir: &Path, out: &mut Vec<PathBuf>, limit: usize) {
    let Ok(rd) = fs::read_dir(dir) else { return };
    for e in rd.filter_map(|e| e.ok()) {
        if out.len() > limit {
            return;
        }
        let p = e.path();
        let Ok(ft) = e.file_type() else { continue };
        if ft.is_dir() {
            collect_files(&p, out, limit);
        } else if fs::metadata(&p).map(|m| m.is_file()).unwrap_or(false) {
            out.push(p);
        }
    }
}

/// 무시된 파일·폴더가 기준 checkout 의 같은 위치 파일을 그대로 복사한 것인지 (git_scan._copied_from)
pub fn copied_from(path: &Path, rel: &str, refp: Option<&Path>) -> bool {
    let Some(refp) = refp else { return false };
    if refp == path {
        return false;
    }
    let src = path.join(rel);
    if src.is_file() {
        return same_file(&src, &refp.join(rel));
    }
    if src.is_dir() {
        let mut files = vec![];
        collect_files(&src, &mut files, MAX_COPY_CHECK_FILES);
        return !files.is_empty()
            && files.len() <= MAX_COPY_CHECK_FILES
            && files
                .iter()
                .all(|f| same_file(f, &refp.join(f.strip_prefix(path).unwrap())));
    }
    false
}

/// 다시 만들 수 있는 ignored 경로(REGENERABLE_IGNORED, *.pyc)를 뺀 나머지만 남김
pub fn keep_ignored_rel(rel: &str) -> bool {
    !(Path::new(rel)
        .components()
        .any(|c| REGENERABLE_IGNORED.contains(&c.as_os_str().to_str().unwrap_or("")))
        || rel.ends_with(".pyc"))
}

/// 하위 어디든 파일이 하나라도 있는지. git 은 파일이 없는 ignored 디렉터리를 status 에 내지 않는데 libgit2 는 냄.
pub fn has_file(dir: &Path) -> bool {
    let Ok(rd) = fs::read_dir(dir) else {
        return false;
    };
    for e in rd.filter_map(|e| e.ok()) {
        let p = e.path();
        let Ok(ft) = e.file_type() else { continue };
        if ft.is_dir() {
            if has_file(&p) {
                return true;
            }
        } else if !(ft.is_symlink() && p.is_dir()) {
            return true;
        }
    }
    false
}
