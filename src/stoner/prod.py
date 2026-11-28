"""레포별 운영 기준. clean(최종 머지 판단)·top(운영 PR 만 보기)·report(prod 반영 단계)가 같이 씀.

값: 브랜치 이름(prod·main …) = 그 브랜치 대상 PR 이 운영 PR / TITLE = PR 제목에 PROD 가 들어간 PR / NONE = 운영 PR 없음.
사람이 정한 값(prod_branch.<레포>)이 있으면 그걸, 없으면 sync 가 추정해 둔 값(prod_guess.<레포>)을 씀.
추정: 원격에 prod 브랜치가 있으면 prod, 없으면 prod 만 나오는 PR 제목과 dev 만 나오는 PR 제목이 각각 여러 개면(한 브랜치로 두 환경을 바꾸는 레포) TITLE,
아니면 main·master.
GitOps·인프라 레포는 dev 설정도 main 으로 머지돼서 main 을 운영으로 보면 틀림 → 제목의 [..._PROD] 표기로 구분."""
import re

from stoner import i18n, store
from stoner.proc import run

TITLE = "title:PROD"
NONE = "-"
TITLE_RE = re.compile(r"(?<![A-Za-z])prod(?:uction)?(?![A-Za-z])", re.I)  # [DP-1_PROD] · "prod 전환" · "allow prod …"
DEV_RE = re.compile(r"(?<![A-Za-z])dev(?:elop)?(?![A-Za-z])", re.I)
FALLBACK = {"prod", "main", "master"}  # 아직 sync 전이라 추정값도 없을 때 (예전 기준)
t = i18n.translator({
    "PR 제목에 PROD": "PROD in PR title", "운영 없음": "no production", "  (추정)": "  (guessed)",
    "레포별 운영 기준 — 운영 PR(최종 반영)으로 볼 기준": "production rule per repo — which PRs count as shipped",
    "↑↓ 레포 · ←→ 값 바꾸기 · i 브랜치 이름 입력 · Enter 저장 · Esc 취소":
        "↑↓ repo · ←→ change · i type branch · Enter save · Esc cancel",
    "{repo} 운영 브랜치 이름: ": "{repo} production branch: ",
})


def label(rule: str) -> str:
    return {TITLE: t("PR 제목에 PROD"), NONE: t("운영 없음")}.get(rule, rule)


def is_prod(rule: str | None, base: str | None, title: str | None) -> bool:
    if rule is None:
        return base in FALLBACK
    if rule == TITLE:
        return bool(TITLE_RE.search(title or ""))
    return rule != NONE and base == rule


def rules(conn) -> dict[str, str]:
    """레포 → 운영 기준 (사람이 정한 값 우선)."""
    out: dict[str, str] = {}
    for key, value in conn.execute("SELECT key, value FROM setting WHERE key LIKE 'prod_guess.%' "
                                   "OR key LIKE 'prod_branch.%' ORDER BY key LIKE 'prod_branch.%'"):
        out[key.split(".", 1)[1]] = value  # prod_branch 가 뒤에 와서 덮어씀
    return out


def confirmed(conn) -> set[str]:
    return {r[0].split(".", 1)[1] for r in conn.execute("SELECT key FROM setting WHERE key LIKE 'prod_branch.%'")}


def remote_bases(path: str) -> list[str]:
    return [b for b in ("prod", "main", "master") if run(
        ["git", "-C", path, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{b}"]) is not None]


def infer(conn, repo: str, path: str) -> str:
    bases = remote_bases(path)
    if "prod" in bases:
        return "prod"
    titles = [r[0] or "" for r in conn.execute("SELECT title FROM pull_request WHERE repo = ?", (repo,))]
    # "dev/prod 분기 검증" 처럼 둘 다 나오는 제목은 빼고, prod 만·dev 만 나오는 PR 이 각각 여러 개일 때
    prod_only = sum(1 for x in titles if TITLE_RE.search(x) and not DEV_RE.search(x))
    dev_only = sum(1 for x in titles if DEV_RE.search(x) and not TITLE_RE.search(x))
    if prod_only >= 2 and dev_only >= 2:
        return TITLE
    return bases[0] if bases else NONE


def repo_paths(conn) -> dict[str, str]:
    paths: dict[str, str] = {}
    for repo, path in conn.execute("SELECT repo, path FROM worktree WHERE removed_at IS NULL ORDER BY is_base DESC"):
        paths.setdefault(repo, path)
    return paths


def guess_new(conn) -> list[str]:
    """정한 값도 추정값도 없는 레포를 추정해서 저장. 새로 추정한 레포 목록."""
    have = set(rules(conn))
    new = []
    for repo, path in repo_paths(conn).items():
        if repo not in have:
            store.set_setting(conn, f"prod_guess.{repo}", infer(conn, repo, path))
            new.append(repo)
    return new


def redetect(conn) -> int:
    """사람이 정하지 않은 레포를 모두 다시 추정 (PR·브랜치가 늘었을 때). 다시 추정한 레포 수."""
    fixed = confirmed(conn)
    n = 0
    with conn:
        for repo, path in repo_paths(conn).items():
            if repo not in fixed:
                store.set_setting(conn, f"prod_guess.{repo}", infer(conn, repo, path))
                n += 1
    return n


def choices(path: str, current: str) -> list[str]:
    out = remote_bases(path) + [TITLE, NONE]
    return out if current in out else [current] + out


def table(conn) -> list[tuple[str, str, bool, list[str]]]:
    """(레포, 운영 기준, 사람이 정했는지, 고를 수 있는 값)."""
    rules_, fixed = rules(conn), confirmed(conn)
    return [(repo, rules_.get(repo, NONE), repo in fixed, choices(path, rules_.get(repo, NONE)))
            for repo, path in sorted(repo_paths(conn).items())]


def save(conn, values: dict[str, str]) -> None:
    with conn:
        for repo, rule in values.items():
            store.set_setting(conn, f"prod_branch.{repo}", rule)


def read_line(scr, y: int, prompt: str, text: str = "") -> str | None:
    """한 줄 입력. Enter 확정 · Esc 취소 (None)."""
    import curses
    curses.curs_set(1)
    try:
        while True:
            scr.move(y, 0)
            scr.clrtoeol()
            scr.addstr(y, 0, prompt + text)
            scr.refresh()
            key = scr.getch()
            if key in (10, 13, curses.KEY_ENTER):
                return text.strip() or None
            if key == 27:
                return None
            if key in (curses.KEY_BACKSPACE, 127, 8):
                text = text[:-1]
            elif 32 < key < 127:  # 브랜치 이름에 쓰는 글자만 (공백 제외)
                text += chr(key)
    finally:
        curses.curs_set(0)


def edit(conn) -> bool:
    """↑↓ 레포 고르기 · ←→ 값 바꾸기 · Enter 저장 · Esc 취소. 저장했으면 True."""
    import curses
    rows = table(conn)
    if not rows:
        return False
    values = {repo: rule for repo, rule, _, _ in rows}

    def run_ui(scr) -> bool:
        curses.curs_set(0)
        cur = 0
        width = max(len(r[0]) for r in rows) + 2
        while True:
            scr.erase()
            scr.addstr(0, 0, t("레포별 운영 기준 — 운영 PR(최종 반영)으로 볼 기준"), curses.A_BOLD)
            scr.addstr(1, 0, t("↑↓ 레포 · ←→ 값 바꾸기 · i 브랜치 이름 입력 · Enter 저장 · Esc 취소"))
            for i, (repo, rule, fixed, _) in enumerate(rows):
                mark = "" if fixed or values[repo] != rule else t("  (추정)")
                text = f"{'›' if i == cur else ' '} {repo:<{width}} ◂ {label(values[repo])} ▸{mark}"
                scr.addstr(3 + i, 0, text, curses.A_REVERSE if i == cur else 0)
            scr.refresh()
            key = scr.getch()
            repo, _, _, opts = rows[cur]
            if key in (curses.KEY_UP, ord("k")):
                cur = (cur - 1) % len(rows)
            elif key in (curses.KEY_DOWN, ord("j")):
                cur = (cur + 1) % len(rows)
            elif key in (curses.KEY_LEFT, curses.KEY_RIGHT, ord("h"), ord("l")):
                step = -1 if key in (curses.KEY_LEFT, ord("h")) else 1
                values[repo] = opts[(opts.index(values[repo]) + step) % len(opts)]
            elif key == ord("i"):
                typed = read_line(scr, 4 + len(rows), t("{repo} 운영 브랜치 이름: ", repo=repo))
                if typed:
                    values[repo] = typed
                    if typed not in opts:
                        opts.insert(0, typed)
            elif key in (10, 13, curses.KEY_ENTER):
                return True
            elif key in (27, ord("q")):
                return False

    if not curses.wrapper(run_ui):
        return False
    save(conn, values)
    return True
