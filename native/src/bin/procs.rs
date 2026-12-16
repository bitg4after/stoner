//! stoner-procs ttys <pid,…> — lanes.surface_sessions 의 `ps -o pid=,tty= -p <pid…>` 대신 libproc 으로 제어 터미널 이름.
//! 출력: 첫 줄 `stoner-procs 1`, 그다음 터미널이 있는 pid 만 `<pid>\t<ttys003 같은 이름>` (ps 가 `??` 로 내는 것은 뺌).
//!
//! stoner-procs codex-files <폴더> — agents._codex_live 의 `ps -axo pid=,comm=` + `lsof -p … -Fpn` 대신 libproc 으로
//! 실행 중인 codex 프로세스가 열어 둔 파일 중 <폴더>/ 아래 것을 찾음 (listen 관리 흐름이 3초마다 부름).
//!
//! 출력: 첫 줄 `stoner-procs 1`, 그다음 `<pid>\t<경로>` 줄. codex 프로세스가 없으면 첫 줄만.
//! codex 프로세스 판정은 실행 파일 경로(proc_pidpath)나 프로세스 이름(proc_name) 중 하나의 이름이 `codex` 인 것
//! (ps comm 의 마지막 이름과 같거나 더 넓게). 프로세스 목록을 못 읽으면 exit 1 → Python 이 ps·lsof 로 함.
//! stoner-procs stoner — stale.scan 의 `ps -axo pid=,ppid=,lstart=,command=` + 줄마다 shlex 대신 (status 마다 약 0.3초).
//! 자기 사용자 프로세스 중 인자 하나라도 `stoner` 를 담은 것만 `<pid>\t<ppid>\t<시작 시각 초>\t<인자를 \x1f 로 이은 것>`.
//! 인자 안의 탭·줄바꿈은 공백으로 바꿈. 인자를 못 읽는 프로세스(ps 가 `(이름)` 으로 내는 것)·좀비는 뺌.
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

    pub fn bsdinfo(pid: c_int) -> Option<libc::proc_bsdinfo> {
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
        (n == size).then(|| unsafe { info.assume_init() })
    }

    /// KERN_PROCARGS2 로 읽은 인자 목록 (ps command 와 같은 출처). 남의 프로세스·끝난 프로세스는 None
    pub fn argv(pid: c_int, buf: &mut Vec<u8>) -> Option<Vec<String>> {
        let mut mib = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid];
        let mut size = buf.len();
        // SAFETY: buf 는 size 바이트, 커널이 쓴 크기를 size 로 돌려줌
        let rc = unsafe {
            libc::sysctl(
                mib.as_mut_ptr(),
                3,
                buf.as_mut_ptr() as *mut c_void,
                &mut size,
                std::ptr::null_mut(),
                0,
            )
        };
        if rc != 0 || size < 4 {
            return None;
        }
        let data = &buf[..size];
        let argc = i32::from_ne_bytes(data[..4].try_into().ok()?);
        let mut rest = &data[4..];
        // 실행 파일 경로와 그 뒤 NUL 채움을 건너뜀
        let end = rest.iter().position(|&b| b == 0)?;
        rest = &rest[end..];
        let start = rest.iter().position(|&b| b != 0)?;
        rest = &rest[start..];
        let mut out = Vec::with_capacity(argc.max(0) as usize);
        for _ in 0..argc {
            let end = rest.iter().position(|&b| b == 0).unwrap_or(rest.len());
            out.push(String::from_utf8_lossy(&rest[..end]).into_owned());
            rest = rest.get(end + 1..).unwrap_or(&[]);
        }
        (!out.is_empty()).then_some(out)
    }

    pub fn argmax() -> usize {
        let mut mib = [libc::CTL_KERN, libc::KERN_ARGMAX];
        let mut value: c_int = 0;
        let mut size = std::mem::size_of::<c_int>();
        // SAFETY: value 는 c_int 크기
        let rc = unsafe {
            libc::sysctl(
                mib.as_mut_ptr(),
                2,
                &mut value as *mut c_int as *mut c_void,
                &mut size,
                std::ptr::null_mut(),
                0,
            )
        };
        if rc == 0 && value > 0 {
            value as usize
        } else {
            1 << 20
        }
    }

    /// 제어 터미널 이름 (ps -o tty 와 같은 devname). 없거나(NODEV) 못 읽으면 None
    pub fn tty(pid: c_int) -> Option<String> {
        let dev = bsdinfo(pid)?.e_tdev;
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
        eprintln!("usage: stoner-procs codex-files <dir> | stoner-procs ttys <pid,...> | stoner-procs stoner");
        std::process::exit(2);
    };
    if let [cmd] = args.as_slice() {
        if cmd == "stoner" {
            return stoner_procs();
        }
    }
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

#[cfg(target_os = "macos")]
fn stoner_procs() {
    use std::io::Write;
    const SZOMB: u32 = 5;
    let Some(pids) = darwin::all_pids() else {
        std::process::exit(1);
    };
    // SAFETY: getuid·getpid 는 실패하지 않음
    let (uid, me) = unsafe { (libc::getuid(), libc::getpid()) };
    let mut buf = vec![0u8; darwin::argmax()];
    let mut out = String::from("stoner-procs 1\n");
    for pid in pids.into_iter().filter(|&p| p != me) {
        let Some(info) = darwin::bsdinfo(pid) else {
            continue;
        };
        if info.pbi_uid != uid || info.pbi_status == SZOMB {
            continue;
        }
        let Some(argv) = darwin::argv(pid, &mut buf) else {
            continue;
        };
        if !argv.iter().any(|a| a.contains("stoner")) {
            continue;
        }
        let args: Vec<String> = argv
            .iter()
            .map(|a| a.replace(['\t', '\n', '\x1f'], " "))
            .collect();
        out.push_str(&format!(
            "{pid}\t{}\t{}\t{}\n",
            info.pbi_ppid,
            info.pbi_start_tvsec,
            args.join("\x1f")
        ));
    }
    let _ = std::io::stdout().write_all(out.as_bytes());
}

#[cfg(not(target_os = "macos"))]
fn main() {
    eprintln!("stoner-procs: macOS only");
    std::process::exit(2);
}
