//! stoner-procs ttys <pid,…> — lanes.surface_sessions 의 `ps -o pid=,tty= -p <pid…>` 대신 libproc 으로 제어 터미널 이름.
//! 출력: 첫 줄 `stoner-procs 1`, 그다음 터미널이 있는 pid 만 `<pid>\t<ttys003 같은 이름>` (ps 가 `??` 로 내는 것은 뺌).
//!
//! stoner-procs codex-files <폴더> — agents._codex_live 의 `ps -axo pid=,comm=` + `lsof -p … -Fpn` 대신 libproc 으로
//! 실행 중인 codex 프로세스가 열어 둔 파일 중 <폴더>/ 아래 것을 찾음 (listen 관리 흐름이 3초마다 부름).
//!
//! 출력: 첫 줄 `stoner-procs 1`, 그다음 `<pid>\t<경로>` 줄. codex 프로세스가 없으면 첫 줄만.
//! codex 프로세스 판정은 실행 파일 경로(proc_pidpath)나 프로세스 이름(proc_name) 중 하나의 이름이 `codex` 인 것
//! (ps comm 의 마지막 이름과 같거나 더 넓게). 프로세스 목록을 못 읽으면 exit 1 → Python 이 ps·lsof 로 함.
//! macOS 전용 (다른 운영체제는 exit 2).

#[cfg(target_os = "macos")]
mod darwin {
    use std::ffi::{c_int, c_void, CStr};

    const PROC_PIDFDVNODEPATHINFO: c_int = 2;
    // struct vnode_fdinfowithpath: proc_fileinfo(24) + vnode_info(152) + vip_path[MAXPATHLEN]
    const VNODE_PATH_SIZE: usize = 1200;
    const VNODE_PATH_OFFSET: usize = 176;

    pub fn all_pids() -> Option<Vec<c_int>> {
        // SAFETY: NULL 버퍼로 부르면 필요한 개수를 돌려줌. 그사이 늘어날 수 있어 넉넉히 잡고 받은 개수만큼만 씀
        let need = unsafe { libc::proc_listallpids(std::ptr::null_mut(), 0) };
        if need <= 0 {
            return None;
        }
        let mut pids: Vec<c_int> = vec![0; need as usize + 64];
        let bytes = (pids.len() * std::mem::size_of::<c_int>()) as c_int;
        // SAFETY: pids 는 bytes 바이트 크기의 버퍼
        let got = unsafe { libc::proc_listallpids(pids.as_mut_ptr() as *mut c_void, bytes) };
        if got <= 0 {
            return None;
        }
        pids.truncate(got as usize);
        Some(pids.into_iter().filter(|&p| p > 0).collect())
    }

    fn base(path: &[u8]) -> &[u8] {
        path.rsplit(|&b| b == b'/').next().unwrap_or(path)
    }

    pub fn is_codex(pid: c_int) -> bool {
        let mut buf = vec![0u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
        // SAFETY: buf 크기만큼만 씀
        let n =
            unsafe { libc::proc_pidpath(pid, buf.as_mut_ptr() as *mut c_void, buf.len() as u32) };
        if n > 0 && base(&buf[..n as usize]) == b"codex" {
            return true;
        }
        let mut name = [0u8; 64];
        // SAFETY: name 크기만큼만 씀
        let n =
            unsafe { libc::proc_name(pid, name.as_mut_ptr() as *mut c_void, name.len() as u32) };
        n > 0 && &name[..n as usize] == b"codex"
    }

    /// 제어 터미널 이름 (ps -o tty 와 같은 devname). 없거나(NODEV) 못 읽으면 None
    pub fn tty(pid: c_int) -> Option<String> {
        let size = std::mem::size_of::<libc::proc_bsdinfo>() as c_int;
        let mut info = std::mem::MaybeUninit::<libc::proc_bsdinfo>::zeroed();
        // SAFETY: info 는 proc_bsdinfo 크기, 돌려준 크기가 같을 때만 읽음
        let n = unsafe {
            libc::proc_pidinfo(
                pid,
                libc::PROC_PIDTBSDINFO,
                0,
                info.as_mut_ptr() as *mut c_void,
                size,
            )
        };
        if n != size {
            return None;
        }
        let dev = unsafe { info.assume_init() }.e_tdev;
        if dev == u32::MAX {
            return None;
        }
        // 가짜 터미널(ttysNNN)은 minor 번호가 이름이라 /dev 항목 하나만 확인 (devname 은 한 번에 0.5ms 가까이 씀)
        let guess = format!("ttys{:03}", dev & 0x00ff_ffff);
        if std::fs::metadata(format!("/dev/{guess}"))
            .is_ok_and(|m| std::os::unix::fs::MetadataExt::rdev(&m) == dev as u64)
        {
            return Some(guess);
        }
        // SAFETY: devname 은 정적 버퍼나 NULL 을 돌려줌
        let name = unsafe { libc::devname(dev as libc::dev_t, libc::S_IFCHR) };
        if name.is_null() {
            return None;
        }
        unsafe { CStr::from_ptr(name) }
            .to_str()
            .ok()
            .filter(|s| !s.is_empty() && !s.starts_with('?'))
            .map(String::from)
    }

    /// pid 가 연 vnode 파일 경로들. 프로세스가 그사이 끝났거나 못 읽으면 빈 목록 (lsof 도 그 pid 는 건너뜀)
    pub fn open_paths(pid: c_int) -> Vec<String> {
        let size = std::mem::size_of::<libc::proc_fdinfo>();
        // SAFETY: NULL 버퍼로 부르면 필요한 바이트 수를 돌려줌
        let need =
            unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDLISTFDS, 0, std::ptr::null_mut(), 0) };
        if need <= 0 {
            return vec![];
        }
        let mut fds: Vec<libc::proc_fdinfo> = Vec::with_capacity(need as usize / size + 32);
        let cap = (fds.capacity() * size) as c_int;
        // SAFETY: fds 는 cap 바이트 크기의 버퍼, 받은 바이트 수만큼만 길이를 늘림
        let got = unsafe {
            libc::proc_pidinfo(
                pid,
                libc::PROC_PIDLISTFDS,
                0,
                fds.as_mut_ptr() as *mut c_void,
                cap,
            )
        };
        if got <= 0 {
            return vec![];
        }
        unsafe { fds.set_len(got as usize / size) };
        let mut out = vec![];
        let mut info = vec![0u8; VNODE_PATH_SIZE];
        for fd in fds
            .iter()
            .filter(|f| f.proc_fdtype as c_int == libc::PROX_FDTYPE_VNODE)
        {
            // SAFETY: info 는 VNODE_PATH_SIZE 바이트
            let n = unsafe {
                libc::proc_pidfdinfo(
                    pid,
                    fd.proc_fd,
                    PROC_PIDFDVNODEPATHINFO,
                    info.as_mut_ptr() as *mut c_void,
                    VNODE_PATH_SIZE as c_int,
                )
            };
            if n as usize != VNODE_PATH_SIZE {
                continue;
            }
            if let Ok(path) = CStr::from_bytes_until_nul(&info[VNODE_PATH_OFFSET..]) {
                if let Ok(path) = path.to_str() {
                    if !path.is_empty() {
                        out.push(path.to_string());
                    }
                }
            }
        }
        out
    }
}

#[cfg(target_os = "macos")]
fn main() {
    use std::io::Write;
    let args: Vec<String> = std::env::args().skip(1).collect();
    let usage = || -> ! {
        eprintln!("usage: stoner-procs codex-files <dir> | stoner-procs ttys <pid,...>");
        std::process::exit(2);
    };
    let [cmd, arg] = args.as_slice() else { usage() };
    match cmd.as_str() {
        "codex-files" => codex_files(arg),
        "ttys" => {
            let mut out = String::from("stoner-procs 1\n");
            for pid in arg.split(',') {
                let Ok(pid) = pid.trim().parse::<std::ffi::c_int>() else {
                    usage()
                };
                if let Some(tty) = darwin::tty(pid).filter(|_| pid > 0) {
                    out.push_str(&format!("{pid}\t{tty}\n"));
                }
            }
            let _ = std::io::stdout().write_all(out.as_bytes());
        }
        _ => usage(),
    }
}

#[cfg(target_os = "macos")]
fn codex_files(dir: &str) {
    use std::io::Write;
    let prefix = format!("{}/", dir.trim_end_matches('/'));
    let Some(pids) = darwin::all_pids() else {
        std::process::exit(1);
    };
    let mut out = String::from("stoner-procs 1\n");
    for pid in pids.into_iter().filter(|&p| darwin::is_codex(p)) {
        for path in darwin::open_paths(pid) {
            if path.starts_with(&prefix) {
                out.push_str(&format!("{pid}\t{path}\n"));
            }
        }
    }
    let _ = std::io::stdout().write_all(out.as_bytes());
}

#[cfg(not(target_os = "macos"))]
fn main() {
    eprintln!("stoner-procs: macOS only");
    std::process::exit(2);
}
