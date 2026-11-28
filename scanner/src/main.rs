//! stoner-scan <root> [--threads N]
//! stoner git_scan.scan(root) 의 libgit2 구현. Worktree 필드 전체를 JSON 배열로 stdout 에 냄.
//! Python 쪽 정본은 src/stoner/git_scan.py 이고, 이 바이너리가 없거나 실패하면 Python 경로가 대신 동작함.
mod common;
mod git;

use common::{discover_repos, reference_checkout, Worktree};
use rayon::prelude::*;
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

// 스레드를 늘려도 8개를 넘으면 이득이 없었음 (디스크·libgit2 내부 락)
const MAX_DEFAULT_THREADS: usize = 8;

struct Job {
    wt: Worktree,
    refp: Option<PathBuf>,
    tips: Arc<Vec<git2::Oid>>,
}

fn parse_args() -> Result<(PathBuf, usize), String> {
    let mut root = None;
    let mut threads = std::thread::available_parallelism()
        .map_or(4, |n| n.get())
        .min(MAX_DEFAULT_THREADS);
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        if arg == "--threads" {
            threads = it
                .next()
                .and_then(|v| v.parse().ok())
                .filter(|n| *n > 0)
                .ok_or("--threads 값이 양의 정수가 아님")?;
        } else if root.is_none() {
            root = Some(PathBuf::from(arg));
        } else {
            return Err(format!("알 수 없는 인자: {arg}"));
        }
    }
    Ok((
        root.ok_or("사용법: stoner-scan <root> [--threads N]")?,
        threads,
    ))
}

fn main() -> ExitCode {
    let (root, threads) = match parse_args() {
        Ok(v) => v,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(2);
        }
    };
    let mut jobs = vec![];
    for (common_dir, _sample) in discover_repos(&root) {
        let (listed, tips) = git::list_worktrees(&common_dir);
        let refp = reference_checkout(&listed);
        let tips = Arc::new(tips);
        jobs.extend(listed.into_iter().map(|wt| Job {
            wt,
            refp: refp.clone(),
            tips: tips.clone(),
        }));
    }
    let pool = match rayon::ThreadPoolBuilder::new().num_threads(threads).build() {
        Ok(p) => p,
        Err(e) => {
            eprintln!("스레드 풀 생성 실패: {e}");
            return ExitCode::FAILURE;
        }
    };
    pool.install(|| {
        // worktree 마다 작업량 차이가 커서 1개씩 나눠 줌
        jobs.par_iter_mut()
            .with_max_len(1)
            .for_each(|j| git::inspect(&mut j.wt, j.refp.as_deref(), &j.tips));
    });
    let wts: Vec<Worktree> = jobs.into_iter().map(|j| j.wt).collect();
    match serde_json::to_writer(std::io::stdout().lock(), &wts) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("JSON 출력 실패: {e}");
            ExitCode::FAILURE
        }
    }
}
