//! libgit2(git2-rs) 로 worktree 목록·상태를 읽음. git 프로세스를 띄우지 않음.
use crate::common::*;
use git2::{DiffOptions, Oid, Repository, Sort, Status, StatusOptions};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};

const ZERO: &str = "0000000000000000000000000000000000000000";

fn head_of(repo: &Repository, text: &str) -> (Option<String>, Option<String>, bool) {
    let t = text.trim();
    if let Some(r) = t.strip_prefix("ref:") {
        let r = r.trim();
        let sha = repo
            .find_reference(r)
            .ok()
            .and_then(|x| x.resolve().ok())
            .and_then(|x| x.target())
            .map(|o| o.to_string())
            .unwrap_or_else(|| ZERO.to_string());
        (
            Some(r.strip_prefix("refs/heads/").unwrap_or(r).to_string()),
            Some(sha),
            false,
        )
    } else {
        (None, Some(t.to_string()), true)
    }
}

/// refs/remotes/* 가 가리키는 커밋 id (git rev-list --remotes)
fn remote_tips(repo: &Repository) -> Vec<Oid> {
    let mut tips = vec![];
    if let Ok(refs) = repo.references_glob("refs/remotes/*") {
        for r in refs.flatten() {
            if let Ok(c) = r.peel_to_commit() {
                tips.push(c.id());
            }
        }
    }
    tips
}

pub fn list_worktrees(common: &Path) -> (Vec<Worktree>, Vec<Oid>) {
    let Ok(repo) = Repository::open(common) else {
        return (vec![], vec![]);
    };
    let name = repo_name(common);
    let cd = Some(common.to_string_lossy().into_owned());
    let mut result = vec![];
    if !repo.is_bare() {
        let (branch, head, detached) = head_of(
            &repo,
            &fs::read_to_string(common.join("HEAD")).unwrap_or_default(),
        );
        // git 은 공용 디렉터리 이름이 .git 이 아니면 그 디렉터리 자체를 경로로 씀
        let real = fs::canonicalize(common)
            .unwrap_or(common.to_path_buf())
            .to_string_lossy()
            .into_owned();
        let path = real.strip_suffix("/.git").unwrap_or(&real).to_string();
        result.push(Worktree {
            repo: name.clone(),
            path,
            branch,
            head,
            common_dir: cd.clone(),
            detached,
            is_main: true,
            ..Default::default()
        });
    }
    let names: Vec<String> = fs::read_dir(common.join("worktrees"))
        .map(|rd| {
            rd.filter_map(|e| e.ok())
                .filter_map(|e| e.file_name().into_string().ok())
                .collect()
        })
        .unwrap_or_default();
    let mut linked = vec![];
    for wname in names.iter().map(|s| s.as_str()) {
        let Ok(wt) = repo.find_worktree(wname) else {
            continue;
        };
        let Ok(text) = fs::read_to_string(common.join("worktrees").join(wname).join("HEAD")) else {
            continue;
        };
        let (branch, head, detached) = head_of(&repo, &text);
        linked.push(Worktree {
            repo: name.clone(),
            path: wt.path().to_string_lossy().into_owned(),
            branch,
            head,
            common_dir: cd.clone(),
            detached,
            prunable: wt.is_prunable(None).unwrap_or(false),
            ..Default::default()
        });
    }
    // git worktree list 는 linked worktree 를 경로순으로 냄 (macOS 는 core.ignorecase 라 대소문자 무시)
    linked.sort_by_key(|w| w.path.to_lowercase());
    result.extend(linked);
    let tips = remote_tips(&repo);
    (result, tips)
}

fn walker<'r>(repo: &'r Repository, tips: &[Oid]) -> Option<git2::Revwalk<'r>> {
    let mut w = repo.revwalk().ok()?;
    w.set_sorting(Sort::NONE).ok()?;
    w.push_head().ok()?;
    for t in tips {
        let _ = w.hide(*t);
    }
    Some(w)
}

fn entry(tree: &git2::Tree, f: &str) -> Option<(Oid, i32)> {
    tree.get_path(Path::new(f))
        .ok()
        .map(|e| (e.id(), e.filemode()))
}

fn landed(repo: &Repository, tips: &[Oid]) -> bool {
    let Some(w) = walker(repo, tips) else {
        return false;
    };
    let mut files: BTreeSet<String> = BTreeSet::new();
    for oid in w.flatten() {
        let Ok(c) = repo.find_commit(oid) else {
            continue;
        };
        if c.parent_count() > 1 {
            continue; // git log --name-only 는 merge 커밋의 파일을 내지 않음
        }
        let Ok(tree) = c.tree() else { continue };
        let ptree = c.parent(0).ok().and_then(|p| p.tree().ok());
        let mut o = DiffOptions::new();
        let Ok(mut diff) = repo.diff_tree_to_tree(ptree.as_ref(), Some(&tree), Some(&mut o)) else {
            continue;
        };
        let _ = diff.find_similar(None); // git log 기본값(diff.renames=true)과 맞춤
        for d in diff.deltas() {
            if let Some(p) = d.new_file().path() {
                files.insert(p.to_string_lossy().into_owned());
            }
        }
    }
    if files.is_empty() {
        return false;
    }
    let Some(head_tree) = repo
        .head()
        .ok()
        .and_then(|h| h.peel_to_commit().ok())
        .and_then(|c| c.tree().ok())
    else {
        return false;
    };
    for base in BASE_BRANCHES {
        let Some(rt) = repo
            .revparse_single(&format!("origin/{base}"))
            .ok()
            .and_then(|o| o.peel_to_commit().ok())
            .and_then(|c| c.tree().ok())
        else {
            continue;
        };
        if files.iter().all(|f| entry(&head_tree, f) == entry(&rt, f)) {
            return true;
        }
    }
    false
}

/// (dirty, ignored 경로들). git status --porcelain 과 --ignored 를 한 번에.
fn status(repo: &Repository) -> Option<(bool, Vec<String>)> {
    let mut o = StatusOptions::new();
    o.include_untracked(true)
        .include_ignored(true)
        .recurse_untracked_dirs(false)
        .recurse_ignored_dirs(false);
    let st = repo.statuses(Some(&mut o)).ok()?;
    let mut dirty = false;
    let mut ignored = vec![];
    for e in st.iter() {
        if e.status() == Status::IGNORED {
            ignored.push(e.path().unwrap_or("").to_string());
        } else {
            dirty = true;
        }
    }
    Some((dirty, ignored))
}

fn dirty_only(repo: &Repository) -> Option<bool> {
    let mut o = StatusOptions::new();
    o.include_untracked(true)
        .include_ignored(false)
        .recurse_untracked_dirs(false);
    Some(!repo.statuses(Some(&mut o)).ok()?.is_empty())
}

fn submodules_clean(repo: &Repository) -> bool {
    let Ok(subs) = repo.submodules() else {
        return false;
    };
    for sub in subs {
        let Ok(srepo) = sub.open() else { continue }; // foreach 는 받아 두지 않은 submodule 을 건너뜀
        match dirty_only(&srepo) {
            Some(false) => {}
            _ => return false,
        }
        let tips = remote_tips(&srepo);
        match walker(&srepo, &tips) {
            Some(mut w) => {
                if w.next().is_some() {
                    return false;
                }
            }
            None => return false,
        }
        if !submodules_clean(&srepo) {
            return false;
        }
    }
    true
}

pub fn inspect(wt: &mut Worktree, refp: Option<&Path>, tips: &[Oid]) {
    let p = PathBuf::from(&wt.path);
    if wt.prunable || !p.exists() {
        wt.prunable = true;
        return;
    }
    wt.has_submodules = p.join(".gitmodules").exists();
    let Ok(repo) = Repository::open(&p) else {
        return;
    };
    // git status 는 git 디렉터리 안에서 실패하므로(core.bare=false 인 .bare 등) 비어 있는 것으로 취급
    let in_gitdir = match (&wt.common_dir, fs::canonicalize(&p)) {
        (Some(c), Ok(rp)) => fs::canonicalize(c).map(|rc| rc == rp).unwrap_or(false),
        _ => false,
    };
    let (dirty, ignored) = if in_gitdir {
        (false, vec![])
    } else {
        status(&repo).unwrap_or((false, vec![]))
    };
    wt.dirty = dirty;
    wt.unpushed = walker(&repo, tips)
        .map(|w| w.flatten().count() as u64)
        .unwrap_or(0);
    wt.unpushed_landed = wt.unpushed > 0 && landed(&repo, tips);
    wt.last_commit_at = repo
        .head()
        .ok()
        .and_then(|h| h.peel_to_commit().ok())
        .map(|c| c.time().seconds());
    for entry in ignored {
        let rel = entry.trim_end_matches('/').to_string();
        // git 은 파일이 하나도 없는 ignored 디렉터리를 status 에 내지 않는데 libgit2 는 냄
        if entry.ends_with('/') && !has_file(&p.join(&rel)) {
            continue;
        }
        if keep_ignored_rel(&rel) && !copied_from(&p, &rel, refp) {
            wt.kept_ignored.push(rel);
        }
    }
    if wt.has_submodules {
        wt.submodules_clean = submodules_clean(&repo);
    }
}
