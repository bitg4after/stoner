"""Rust 바이너리 빌드·설치. stoner setup·update 가 부르고, stoner install-scanner 로 따로 실행도 됨.

- 스캐너(scanner/ → stoner-scan): git_scan.scan 의 libgit2 구현
- hook·MCP(native/ → stoner-hook·stoner-wait·stoner-mcp): hook 빠른 경로·Claude 깨우기 대기자·MCP 서버.
  Python 과 같은 결과를 내고, 처리 못 하는 요청은 같은 실행 환경의 Python 으로 넘김

빌드한 파일은 stoner 가 설치된 Python 환경의 bin(sys.prefix/bin, 기본 ~/.stoner/venv/bin)에 둠.
설치 위치를 바꿔도(STONER_HOME) 따라가고, stoner uninstall 이 실행 환경을 지울 때 같이 지워짐.
소스 폴더 안(scanner/target/release)에서 바로 실행하면 같은 파일이 1.6배쯤 느렸음
(14코어 macOS 실측: 소스 폴더 1.84초, uv 설치 폴더 1.21초, ~/.local/bin 1.14초, CPU 시간은 같음).
설치할 때 소스 지문(Cargo.toml·Cargo.lock·src 의 .rs·바이너리에 넣는 파일·빌드 환경변수의 해시)을 남기고,
지문이 지금 소스와 다르면 쓰지 않음 → 소스만 받고 다시 빌드하지 않은 상태에서 옛 바이너리가 다른 규칙으로 도는 일을 막음.
스캐너는 git_scan 이 실행 전에 지문을 확인함. hook·MCP 는 에이전트 설정에 적힌 명령이 파일 유무만 보므로(hooks_install)
지문이 안 맞는데 다시 빌드도 못 하면 지움 → Python 으로 동작."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from stoner import distribution, i18n

_EN = {
    "Homebrew 패키지가 Rust 바이너리를 관리함": "Homebrew manages the Rust binaries",
    "Homebrew Rust 바이너리 일부 또는 전부 없음 → Python 으로 동작":
        "Some or all Homebrew Rust binaries are missing; those components use Python",
    "Rust 스캐너": "Rust scanner", "Rust hook·MCP": "Rust hook·MCP",
    "{label} 소스 {path} 없음 → 건너뜀 (Python 으로 동작)": "{label} source {path} not found → skipped (Python is used)",
    "{label}: 이미 최신 ({path})": "{label}: up to date ({path})",
    "Rust(cargo) 가 없음. rustup 공식 설치 스크립트(https://sh.rustup.rs)로 ~/.cargo 에 설치할까?":
        "Rust (cargo) is missing. Install it to ~/.cargo with the official rustup script (https://sh.rustup.rs)?",
    "Rust 없음 → Python 으로 동작 (https://rustup.rs 설치 후 stoner install-scanner)":
        "Rust not found → Python is used (install from https://rustup.rs, then run stoner install-scanner)",
    "Rust 설치 실패 → Python 으로 동작": "Rust install failed → Python is used",
    "C 컴파일러 없음 → xcode-select --install 후 stoner install-scanner": "no C compiler → run xcode-select --install, then stoner install-scanner",
    "C 컴파일러 없음 → cc(gcc·clang) 설치 후 stoner install-scanner": "no C compiler → install cc (gcc or clang), then stoner install-scanner",
    "{label} 빌드 중 (20초 안팎)": "building {label} (about 20 seconds)",
    "{label} 빌드 실패 → Python 으로 동작": "{label} build failed → Python is used",
    "{label} 설치 ({sec}초): {path}": "{label} installed ({sec}s): {path}",
    "{label}: 소스보다 오래된 바이너리 제거 → Python 으로 동작": "{label}: removed binaries older than the source → Python is used",
}
t = i18n.translator(_EN)

ROOT = Path(__file__).resolve().parents[2]
SHARED = Path(__file__).resolve().parent / "shared"


@dataclass(frozen=True)
class Crate:
    label: str                      # 화면 표시 (번역 키)
    src: Path
    bins: tuple[str, ...]
    stamp: str                      # 지문 파일 이름 (bin 폴더의 <stamp>.sha256)
    extra: tuple[Path, ...] = ()    # include_str! 로 바이너리에 넣는 파일
    schema_env: bool = False        # 빌드할 때 STONER_SCHEMA_VERSION 을 넣을지 (DB 스키마가 다르면 Python 에 넘기려고)
    remove_stale: bool = False      # 지문이 안 맞는데 다시 빌드 못 하면 지울지 (실행하는 쪽이 지문을 확인하지 않는 바이너리)

    def env(self) -> dict[str, str]:
        """빌드 환경변수. 바이너리에 들어가는 값이라 지문에도 넣음"""
        if not self.schema_env:
            return {}
        from stoner import store
        return {"STONER_SCHEMA_VERSION": str(store.SCHEMA_VERSION)}


SCANNER = Crate("Rust 스캐너", ROOT / "scanner", ("stoner-scan",), "stoner-scan")
NATIVE = Crate("Rust hook·MCP", ROOT / "native", ("stoner-hook", "stoner-wait", "stoner-mcp", "stoner-procs",
                                                     "stoner-decide"),
               "stoner-native",
               extra=(SHARED / "strings.json", SHARED / "mcp_tools.json", SHARED / "top_dispatch.sql"), schema_env=True, remove_stale=True)
SRC = SCANNER.src


def crates() -> tuple[Crate, ...]:
    return (SCANNER, NATIVE)


def bin_dir() -> Path:
    if prefix := distribution.brew_prefix():
        return prefix / "libexec/bin"
    return Path(sys.prefix) / "bin"


def installed_path(crate: Crate | None = None, name: str | None = None) -> Path:
    return bin_dir() / (name or (crate or SCANNER).bins[0])


def stamp_path(crate: Crate | None = None) -> Path:
    return bin_dir() / f"{(crate or SCANNER).stamp}.sha256"


def _files(crate: Crate) -> list[Path]:
    return [*(installed_path(crate, b) for b in crate.bins), stamp_path(crate)]


def fingerprint(crate: Crate | None = None) -> str | None:
    crate = crate or SCANNER
    files = [crate.src / "Cargo.toml", crate.src / "Cargo.lock"] + sorted((crate.src / "src").rglob("*.rs"))
    if not all(f.is_file() for f in files[:2]):
        return None
    h = hashlib.sha256()
    for f in files:
        h.update(str(f.relative_to(crate.src)).encode() + b"\0" + f.read_bytes() + b"\0")
    for f in crate.extra:
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    for k, v in sorted(crate.env().items()):
        h.update(f"{k}={v}".encode() + b"\0")
    return h.hexdigest()


def current(crate: Crate | None = None) -> bool:
    """설치된 바이너리가 모두 있고 지금 소스로 빌드한 것인지."""
    crate = crate or SCANNER
    if distribution.brew_prefix():
        # Homebrew installs a matching wheel and binaries as one keg.
        return all(os.access(installed_path(crate, b), os.X_OK) for b in crate.bins)
    stamp = stamp_path(crate)
    if not (all(os.access(installed_path(crate, b), os.X_OK) for b in crate.bins) and stamp.is_file()):
        return False
    fp = fingerprint(crate)
    return fp is not None and stamp.read_text().strip() == fp


def native_ready() -> bool:
    """hook·MCP Rust 바이너리를 쓸 수 있는지 (지금 소스로 빌드돼 있음)."""
    return current(NATIVE)


def cargo() -> str | None:
    found = shutil.which("cargo")
    fallback = Path.home() / ".cargo/bin/cargo"  # rustup 직후에는 PATH 에 아직 없음
    return found or (str(fallback) if os.access(fallback, os.X_OK) else None)


def _has_cc() -> bool:
    if sys.platform == "darwin":
        return subprocess.run(["xcode-select", "-p"], capture_output=True).returncode == 0
    return bool(shutil.which("cc"))


def _ask(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _install_rust() -> bool:
    # 공식 안내 그대로: https 강제 + TLS 1.2 이상, minimal 프로필(rustc·cargo·rust-std)
    cmd = "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal"
    return subprocess.run(["sh", "-c", cmd]).returncode == 0


def _drop_stale(crate: Crate, dry_run: bool) -> None:
    found = [p for p in _files(crate) if p.exists()]
    if not crate.remove_stale or dry_run or not found:
        return
    for p in found:
        p.unlink()
    print(t("{label}: 소스보다 오래된 바이너리 제거 → Python 으로 동작", label=t(crate.label)))


def _build(crate: Crate, exe: str) -> bool:
    print(t("{label} 빌드 중 (20초 안팎)", label=t(crate.label)))
    fp = fingerprint(crate)
    started = time.monotonic()
    # 빌드 결과(약 100MB)를 소스 폴더에 남기지 않으려고 임시 폴더에서 빌드하고 지움.
    # 다시 빌드는 소스가 바뀔 때만이고, 받아 둔 crate 는 ~/.cargo 에 있어서 다운로드는 다시 안 함
    build_dir = tempfile.mkdtemp(prefix=f"{crate.stamp}-build-")
    try:
        r = subprocess.run([exe, "build", "--release", "--locked", "--quiet", "--manifest-path", str(crate.src / "Cargo.toml")],
                           capture_output=True, text=True, env={**os.environ, **crate.env(), "CARGO_TARGET_DIR": build_dir})
        built = [Path(build_dir) / "release" / b for b in crate.bins]
        if r.returncode != 0 or not all(p.is_file() for p in built):
            print(t("{label} 빌드 실패 → Python 으로 동작", label=t(crate.label)))
            print("\n".join(r.stderr.strip().splitlines()[-15:]))
            return False
        bin_dir().mkdir(parents=True, exist_ok=True)
        for path, name in zip(built, crate.bins):
            tmp = bin_dir() / f".{name}.tmp"
            shutil.copy2(path, tmp)
            os.replace(tmp, installed_path(crate, name))  # 실행 중인 프로세스가 있어도 파일을 통째로 바꿈
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)
    stamp_path(crate).write_text(fp + "\n")
    print(t("{label} 설치 ({sec}초): {path}", label=t(crate.label), sec=round(time.monotonic() - started),
            path=", ".join(str(installed_path(crate, b)) for b in crate.bins)))
    return True


def install(ask_rust: bool, dry_run: bool = False) -> bool:
    """스캐너·hook·MCP 바이너리를 빌드해 stoner 설치 환경의 bin 에 넣음. 이미 최신이면 건너뜀.
    모두 설치(또는 최신 확인)되면 True. ask_rust: cargo 가 없을 때 터미널에서 rustup 설치를 물을지
    (update 처럼 묻지 않을 곳은 False). 빌드 못 한 hook·MCP 바이너리가 소스보다 오래됐으면 지움."""
    if distribution.brew_prefix():
        ready = all(current(crate) for crate in crates())
        print(t("Homebrew 패키지가 Rust 바이너리를 관리함" if ready else
                "Homebrew Rust 바이너리 일부 또는 전부 없음 → Python 으로 동작"))
        return ready
    todo = []
    for crate in crates():
        if fingerprint(crate) is None:
            print(t("{label} 소스 {path} 없음 → 건너뜀 (Python 으로 동작)", label=t(crate.label), path=crate.src))
        elif current(crate):
            print(t("{label}: 이미 최신 ({path})", label=t(crate.label), path=installed_path(crate)))
        else:
            todo.append(crate)
    if not todo:
        return all(current(c) for c in crates())
    exe = cargo()
    if not exe and ask_rust and not dry_run and _ask(t("Rust(cargo) 가 없음. rustup 공식 설치 스크립트(https://sh.rustup.rs)로 ~/.cargo 에 설치할까?")):
        if _install_rust():
            exe = cargo()
        else:
            print(t("Rust 설치 실패 → Python 으로 동작"))
    elif not exe:
        print(t("Rust 없음 → Python 으로 동작 (https://rustup.rs 설치 후 stoner install-scanner)"))
    if exe and not _has_cc():
        print(t("C 컴파일러 없음 → xcode-select --install 후 stoner install-scanner" if sys.platform == "darwin"
                else "C 컴파일러 없음 → cc(gcc·clang) 설치 후 stoner install-scanner"))
        exe = None
    ok = True
    for crate in todo:
        if exe and dry_run:
            print(t("{label} 빌드 중 (20초 안팎)", label=t(crate.label)))
            ok = False
        elif not (exe and _build(crate, exe)):
            _drop_stale(crate, dry_run)
            ok = False
    return ok


def uninstall(dry_run: bool) -> list[Path]:
    if distribution.brew_prefix():
        return []
    removed = [p for c in crates() for p in _files(c) if p.exists()]
    if not dry_run:
        for p in removed:
            p.unlink()
    return removed
