import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from stoner.proc import run

TICKET_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")

# 정리 대상에서 빼는 ignored 경로. 다시 만들 수 있는 것만 둠
REGENERABLE_IGNORED = {
    ".venv", "venv", "__pycache__", ".direnv", "node_modules", ".idea", ".pytest_cache",
    ".ruff_cache", ".mypy_cache", "target", "dist", "build", ".DS_Store", ".tox", "site", ".cache",
    ".terraform", "htmlcov", ".coverage",
}
BASE_BRANCHES = ("prod", "main", "master", "dev", "develop")
MAX_COPY_CHECK_FILES = 200  # 무시된 폴더를 기준 checkout 과 비교할 때 볼 최대 파일 수 (넘으면 비교 안 하고 남김)


@dataclass
class Worktree:
    repo: str
    path: Path
    branch: str | None
    head: str | None
    common_dir: Path | None = None
    detached: bool = False
    prunable: bool = False
    is_main: bool = False
    dirty: bool = False
    unpushed: int = 0
    kept_ignored: list[str] = field(default_factory=list)
    unpushed_landed: bool = False  # 미푸시 커밋의 내용이 이미 원격 기준 브랜치에 있음 (rebase·squash 머지 후 원격 브랜치 삭제)
    has_submodules: bool = False
    submodules_clean: bool = False  # submodule 안쪽까지 로컬 변경·원격에 없는 커밋이 없음 → --force 로 지워도 잃는 게 없음
    last_commit_at: int | None = None

    @property
    def ticket_key(self) -> str | None:
        # 브랜치명 우선, 없으면 디렉터리명 (detached HEAD worktree 대응)
        return extract_ticket(self.branch or "") or extract_ticket(self.path.name)


def extract_ticket(text: str) -> str | None:
    m = TICKET_RE.search(text)
    return m.group(1) if m else None


# 레포를 찾아 내려갈 깊이 (root 아래 몇 단계까지). ~/code/org/repo, 묶음 폴더/worktree 같은 배치를 덮음
SCAN_DEPTH = 3
# 레포가 있을 리 없는데 하위 폴더가 많아 탐색만 느려지는 폴더
SKIP_DIRS = {"node_modules", "Library", "Applications", "site-packages", "__pycache__"}


def _common_dir(d: Path) -> Path | None:
    out = run(["git", "-C", str(d), "rev-parse", "--path-format=absolute", "--git-common-dir"])
    return Path(out.strip()) if out else None


def discover_repos(root: Path, depth: int = SCAN_DEPTH) -> dict[Path, Path]:
    """git common dir → 대표 경로. 같은 레포의 worktree 가 여러 디렉터리에 흩어져 있어도 하나로 묶음.
    .git(파일 또는 폴더)이 있는 폴더를 만나면 레포로 보고 그 안은 더 내려가지 않음 (worktree 는 git worktree list 로 찾음).
    .git 이 없는 bare 레포 묶음(.bare + main/·티켓/ 하위 폴더)은 하위 폴더의 .git 으로 찾음."""
    repos: dict[Path, Path] = {}
    if (root / ".git").exists() and root != Path.home():  # root 자체가 레포 (홈 폴더 dotfiles 레포는 제외)
        common = _common_dir(root)
        return {common: root} if common else {}

    def walk(d: Path, left: int) -> None:
        try:
            children = sorted(d.iterdir())
        except OSError:  # 권한 없는 폴더
            return
        for c in children:
            if c.name.startswith(".") or c.name in SKIP_DIRS or not c.is_dir() or c.is_symlink():
                continue
            if (c / ".git").exists():
                common = _common_dir(c)
                if common:
                    repos.setdefault(common, c)
                continue
            if left > 1:
                walk(c, left - 1)

    walk(root, depth)
    return repos


def repo_name(common_dir: Path) -> str:
    # .bare / .git 은 레포 디렉터리 이름이 아니므로 한 단계 위를 씀
    return common_dir.parent.name if common_dir.name in (".bare", ".git") else common_dir.name


def parse_worktree_porcelain(text: str) -> list[dict]:
    entries, cur = [], {}
    for line in text.splitlines():
        if not line:
            if cur:
                entries.append(cur)
            cur = {}
            continue
        key, _, value = line.partition(" ")
        cur[key] = value
    if cur:
        entries.append(cur)
    return entries


def list_worktrees(common_dir: Path, sample: Path) -> list[Worktree]:
    out = run(["git", "-C", str(sample), "worktree", "list", "--porcelain"])
    if out is None:
        return []
    name = repo_name(common_dir)
    result = []
    for i, e in enumerate(parse_worktree_porcelain(out)):
        if "bare" in e:
            continue
        branch = e.get("branch", "").removeprefix("refs/heads/") or None
        result.append(Worktree(
            repo=name,
            path=Path(e["worktree"]),
            branch=branch,
            head=e.get("HEAD"),
            common_dir=common_dir,
            detached="detached" in e,
            prunable="prunable" in e,
            # 비-bare 레포에서 첫 항목은 원본 checkout 이라 지우면 안 됨
            is_main=(i == 0),
        ))
    return result


def _same_file(a: Path, b: Path) -> bool:
    """내용이 같은지. 비밀값이 든 파일(.envrc.local 등)도 있어서 내용을 꺼내 보이지 않고 해시로만 비교."""
    import hashlib
    try:
        if not b.is_file() or a.stat().st_size != b.stat().st_size:
            return False
        return hashlib.sha256(a.read_bytes()).digest() == hashlib.sha256(b.read_bytes()).digest()
    except OSError:
        return False


def _copied_from(path: Path, rel: str, ref: Path | None) -> bool:
    """무시된 파일·폴더가 기준 checkout 의 같은 위치 파일을 그대로 복사한 것인지 (.envrc.local·settings.local.json 등).
    그렇다면 worktree 를 지워도 기준 checkout 에 남아 있어서 잃는 게 없음."""
    if ref is None or ref == path:
        return False
    src = path / rel
    if src.is_file():
        return _same_file(src, ref / rel)
    if src.is_dir():
        files = [f for f in src.rglob("*") if f.is_file()]
        return 0 < len(files) <= MAX_COPY_CHECK_FILES and all(_same_file(f, ref / f.relative_to(path)) for f in files)
    return False


def _status(path: str) -> list[str] | None:
    """git status 를 --ignored 로 한 번만 불러 변경·무시 항목을 같이 얻음. 실패하면 None.
    -z: 한글 등 비ASCII 경로를 따옴표 없이 그대로 받음 (core.quotepath 영향 없음)."""
    out = run(["git", "-C", path, "status", "--porcelain", "-z", "--ignored"])
    if out is None:
        return None
    entries, parts = [], out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        if entry:
            entries.append(entry)
            if entry[:1] in "RC":  # 이름 바꾸기·복사는 뒤에 원래 경로가 한 칸 더 붙음
                i += 1
        i += 1
    return entries


def _kept_ignored(path: Path, ref: Path | None = None, entries: list[str] | None = None) -> list[str]:
    entries = _status(str(path)) if entries is None else entries
    kept = []
    for line in entries or []:
        if not line.startswith("!! "):
            continue
        rel = line[3:].rstrip("/")
        if set(Path(rel).parts) & REGENERABLE_IGNORED or rel.endswith(".pyc"):
            continue
        if not _copied_from(path, rel, ref):
            kept.append(rel)
    return kept


def _landed(path: str) -> bool:
    """원격에 없는 커밋들이 바꾼 파일이, 원격 기준 브랜치 중 하나와 모두 같은 내용인지.
    rebase·squash 로 머지되면 커밋 해시는 달라도 내용은 기준 브랜치에 들어가 있음 → 지워도 잃는 게 없음."""
    # -z: 한글 파일명이 따옴표 형태("\\355...")로 나오면 아래 diff 경로와 안 맞아 '같음'으로 오판함
    files = [f.strip("\n") for f in (run(["git", "-C", path, "log", "--name-only", "-z", "--format=", "HEAD",
                                           "--not", "--remotes"]) or "").split("\0") if f.strip("\n")]
    if not files:
        return False
    for base in BASE_BRANCHES:
        ref = f"origin/{base}"
        if run(["git", "-C", path, "rev-parse", "--verify", "-q", ref]) is None:
            continue
        r = subprocess.run(["git", "-C", path, "diff", "--quiet", "HEAD", ref, "--", *sorted(set(files))],
                           capture_output=True)
        if r.returncode == 0:
            return True
    return False


def inspect(wt: Worktree, ref: Path | None = None) -> Worktree:
    """ref: 같은 레포의 기준 checkout (무시된 파일이 복사본인지 비교용).
    stoner clean 의 삭제 직전 재확인(gc._still_safe)도 이 함수를 씀. Rust 스캐너를 여기에 연결하지 않은 이유: libgit2 가
    저장소를 못 열면 빈 값(깨끗함)으로 끝나는데, 그 오판이 삭제 판단으로 가지 않게 git 명령 경로를 유지함."""
    if wt.prunable or not wt.path.exists():
        wt.prunable = True
        return wt
    p = str(wt.path)
    entries = _status(p)
    wt.dirty = any(not e.startswith("!! ") for e in entries or [])
    count = run(["git", "-C", p, "rev-list", "--count", "HEAD", "--not", "--remotes"])
    wt.unpushed = int(count.strip()) if count else 0
    wt.unpushed_landed = bool(wt.unpushed) and _landed(p)
    ts = run(["git", "-C", p, "log", "-1", "--format=%ct"])
    wt.last_commit_at = int(ts.strip()) if ts and ts.strip() else None
    wt.kept_ignored = _kept_ignored(wt.path, ref, entries or [])
    wt.has_submodules = (wt.path / ".gitmodules").exists()
    if wt.has_submodules:
        # 받아 둔 submodule 마다 변경·원격에 없는 커밋을 출력. 명령이 실패하면 깨끗하다고 보지 않음
        out = run(["git", "-C", p, "submodule", "foreach", "--quiet", "--recursive",
                   "git status --porcelain; git rev-list HEAD --not --remotes"])
        wt.submodules_clean = out is not None and not out.strip()
    return wt


def reference_checkout(worktrees: list[Worktree]) -> Path | None:
    """같은 레포 worktree 중 기준 checkout: 원본 checkout > 기준 브랜치(prod·main 등) worktree."""
    for wt in worktrees:
        if wt.is_main and not wt.prunable:
            return wt.path
    for name in BASE_BRANCHES:
        for wt in worktrees:
            if wt.branch == name and not wt.prunable:
                return wt.path
    return None


# Rust 스캐너(scanner/). 선택 설치이고, 못 찾거나 실패하면 Python 경로로 동작함
SCAN_BIN_ENV = "STONER_SCAN_BIN"
SCAN_MODE_ENV = "STONER_SCAN"  # python 이면 Rust 스캐너를 쓰지 않음
SCAN_TIMEOUT = 120


def scanner_binary() -> str | None:
    """STONER_SCAN_BIN > stoner setup·install-scanner 가 stoner 설치 환경에 넣은 스캐너 (지금 소스로 빌드한 것만)."""
    if os.environ.get(SCAN_MODE_ENV) == "python":
        return None
    if os.environ.get(SCAN_BIN_ENV):
        return os.environ[SCAN_BIN_ENV]
    from stoner import scanner
    return str(scanner.installed_path()) if scanner.current() else None


def _scan_rust(binary: str, root: Path) -> list[Worktree] | None:
    """실패(종료코드≠0·타임아웃·JSON 형식 불일치)는 None. 호출한 쪽이 Python 경로로 넘어감."""
    try:
        r = subprocess.run([binary, str(root)], capture_output=True, timeout=SCAN_TIMEOUT)
        if r.returncode != 0:
            return None
        return [Worktree(**{**d, "path": Path(d["path"]),
                            "common_dir": Path(d["common_dir"]) if d["common_dir"] else None})
                for d in json.loads(r.stdout)]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None


def scan(root: Path) -> list[Worktree]:
    binary = scanner_binary()
    found = _scan_rust(binary, root) if binary else None
    return found if found is not None else _scan_python(root)


def _scan_python(root: Path) -> list[Worktree]:
    jobs: list[tuple[Worktree, Path | None]] = []
    for common_dir, sample in discover_repos(root).items():
        listed = list_worktrees(common_dir, sample)
        ref = reference_checkout(listed)
        jobs += [(wt, ref) for wt in listed]
    # 코어 수보다 많으면 git 프로세스끼리 경쟁해서 오히려 느려짐 (14코어 실측: 16개 3.3초 → 8개 2.0초)
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        return list(pool.map(lambda job: inspect(*job), jobs))


def local_state(wt: Worktree) -> str:
    if wt.prunable:
        return "missing"
    flags = []
    if wt.dirty:
        flags.append("dirty")
    if wt.unpushed:
        flags.append(f"unpushed{wt.unpushed}" + ("(landed)" if wt.unpushed_landed else ""))
    if wt.kept_ignored:
        flags.append(f"ignored{len(wt.kept_ignored)}")
    return ",".join(flags) or "clean"


def github_slug(path: Path) -> str | None:
    url = run(["git", "-C", str(path), "remote", "get-url", "origin"])
    if not url:
        return None
    m = re.search(r"github\.com[:/]([^/]+/[^/\s]+?)(?:\.git)?\s*$", url)
    return m.group(1) if m else None
