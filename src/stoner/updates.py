"""업데이트 확인. 소스 checkout 이 따라가는 원격 브랜치(upstream, 예: origin/prod)에 stoner 소스를 바꾼 커밋이
새로 있는지 하루 한 번 확인해 DB 설정에 남김. 알림은 top·status·doctor 가 이 값을 읽어 보여 줌.
자동으로 받지는 않음 — 사용자 checkout 을 바꾸는 일이라 stoner update 로 직접 받게 함."""
import os
import re
import sqlite3
import subprocess
import sys
import time

from stoner import distribution, i18n, store
from stoner.proc import run

_EN = {
    "Homebrew 설치 · 확인: {check} · 업데이트: {upgrade}":
        "Homebrew install · check: {check} · update: {upgrade}",
    "Homebrew 최신": "Homebrew is up to date",
    "Homebrew 업데이트 확인 실패: {error}": "Homebrew update check failed: {error}",
    "업데이트 있음 {cur} → {new} · stoner update": "update available {cur} → {new} · stoner update",
    "업데이트 있음 (변경 {n}개) · stoner update": "update available ({n} changes) · stoner update",
    "최신 ({version}, {branch})": "up to date ({version}, {branch})",
    "확인 못 함: {why}": "could not check: {why}",
    "소스가 git checkout 이 아님": "the source is not a git checkout",
    "브랜치에 upstream 이 없음": "the branch has no upstream",
    "원격을 받지 못함 (네트워크·인증 확인)": "could not fetch the remote (check network and auth)",
    "stoner 업데이트 있음": "stoner update available",
    "사용자에게 한 번 전할 것. 바뀐 점: stoner changelog --since {cur}":
        "Tell the user once. What changed: stoner changelog --since {cur}",
}
t = i18n.translator(_EN)

CHECK_EVERY = 24 * 3600
NOTIFIED = "update_notified_at"  # dispatcher 에게 업데이트를 마지막으로 알린 시각
KEYS = ("update_checked_at", "update_behind", "update_version", "update_branch", "update_error")


def brew_update_message() -> str:
    return t("Homebrew 설치 · 확인: {check} · 업데이트: {upgrade}",
             check=f"brew outdated {distribution.BREW_FORMULA}", upgrade=distribution.BREW_UPGRADE)


def _src():
    from stoner import lifecycle  # lifecycle 은 설치 관련 모듈을 불러와서 확인할 때만
    return lifecycle.SRC


def _git(*args: str, timeout: int = 30) -> str | None:
    out = run(["git", "-C", str(_src()), *args], timeout=timeout)
    return out.strip() if out is not None else None


def _version(pyproject_text: str | None) -> str | None:
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text or "", re.M)
    return m.group(1) if m else None


def current_version() -> str | None:
    path = _src() / "pyproject.toml"
    return _version(path.read_text()) if path.exists() else None


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _latest_release() -> str | None:
    """Homebrew 설치: 공개 저장소의 가장 새 릴리스 태그(vX.Y.Z) 버전. 못 받으면 None (tap 갱신 없이 새 버전을 알려고)."""
    from stoner import lifecycle
    out = run(["git", "ls-remote", "--tags", "--refs", lifecycle.STANDALONE_URL, lifecycle.RELEASE_TAGS], timeout=30)
    if out is None:
        return None
    versions = [m.group(1) for line in out.splitlines() if (m := re.search(r"refs/tags/v(\d+(?:\.\d+)*)$", line))]
    return max(versions, key=_key, default="")


def check(conn: sqlite3.Connection, now: float, force: bool = False) -> dict:
    """마지막 확인이 하루 안이면 저장된 결과만 돌려줌. force 면 바로 확인. 실패해도 예외 없이 이유만 남김."""
    saved = state(conn)
    if os.environ.get("STONER_NO_UPDATE_CHECK") or (not force and now - saved["checked_at"] < CHECK_EVERY):
        return saved
    result = {"checked_at": now, "behind": 0, "version": None, "branch": None, "error": None}
    if distribution.brew_prefix():
        latest, current = _latest_release(), current_version()
        if latest is None:
            result["error"] = "원격을 받지 못함 (네트워크·인증 확인)"
        elif latest and current and _key(latest) > _key(current):
            result["behind"], result["version"] = 1, latest
        with conn:
            for key in KEYS:
                value = result[key.removeprefix("update_")]
                store.set_setting(conn, key, "" if value is None else str(value))
        return result
    is_git = _git("rev-parse", "--git-dir") is not None
    upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}") if is_git else None
    if not is_git:
        result["error"] = "소스가 git checkout 이 아님"
    elif not upstream:
        result["error"] = "브랜치에 upstream 이 없음"
    else:
        remote, _, branch = upstream.partition("/")
        result["branch"] = upstream
        if store.get_setting(conn, "update_channel", "main") == "release":
            from stoner import lifecycle
            target, result["error"] = lifecycle.release_target(remote)
            result["branch"] = f"{remote} {lifecycle.RELEASE_TAGS}"
            if target:
                result["behind"] = int(_git("rev-list", "--count", f"HEAD..{target}", "--", ".") or 0)
                prefix = _git("rev-parse", "--show-prefix") or ""
                result["version"] = _version(_git("show", f"{target}:{prefix}pyproject.toml"))
        elif _git("fetch", "--quiet", remote, branch, timeout=60) is None:
            result["error"] = "원격을 받지 못함 (네트워크·인증 확인)"
        else:
            # 소스가 큰 레포의 하위 폴더일 수 있음 (예: packages/stoner) → 이 폴더를 바꾼 커밋만 셈
            result["behind"] = int(_git("rev-list", "--count", "HEAD..@{u}", "--", ".") or 0)
            prefix = _git("rev-parse", "--show-prefix") or ""
            result["version"] = _version(_git("show", f"@{{u}}:{prefix}pyproject.toml"))
    with conn:
        for key in KEYS:
            value = result[key.removeprefix("update_")]
            store.set_setting(conn, key, "" if value is None else str(value))
    return result


def state(conn: sqlite3.Connection) -> dict:
    get = lambda k: store.get_setting(conn, k, "")  # noqa: E731
    return {"checked_at": float(get("update_checked_at") or 0), "behind": int(get("update_behind") or 0),
            "version": get("update_version") or None, "branch": get("update_branch") or None,
            "error": get("update_error") or None}


def mark_updated(conn: sqlite3.Connection, now: float) -> None:
    """stoner update 로 받은 직후: 받을 것이 없다고 기록 (다음 확인까지 알림이 남지 않게)."""
    with conn:
        store.set_setting(conn, "update_checked_at", str(now))
        store.set_setting(conn, "update_behind", "0")


def notice(conn: sqlite3.Connection) -> str | None:
    """업데이트가 있으면 한 줄 알림 (top·status 용). 없거나 확인 못 했으면 None."""
    s = state(conn)
    if not s["behind"]:
        return None
    cur = current_version()
    if s["version"] and cur and s["version"] != cur:
        return t("업데이트 있음 {cur} → {new} · stoner update", cur=cur, new=s["version"])
    return t("업데이트 있음 (변경 {n}개) · stoner update", n=s["behind"])


def notify_dispatcher(conn: sqlite3.Connection, now: float) -> bool:
    """업데이트가 있으면 하루 한 번 dispatcher 에게 알려 사용자에게 전하게 함. dispatcher 를 쓰지 않으면 보내지 않음."""
    text = notice(conn)
    last = float(store.get_setting(conn, NOTIFIED, "") or 0)
    if not text or not store.get_setting(conn, "dispatcher_command", "") or now - last < CHECK_EVERY:
        return False
    from stoner import mailbox
    with conn:
        store.set_setting(conn, NOTIFIED, str(int(now)))  # hook 과 같은 모양 (정수 초)
    mailbox.send(conn, kind="event", sender="stoner", to_type="role", to_value="dispatcher",
                 subject=t("stoner 업데이트 있음"), now=now,
                 body="🎁 " + text + "\n" + t("사용자에게 한 번 전할 것. 바뀐 점: stoner changelog --since {cur}",
                                              cur=current_version() or "?"))
    return True


def summary(conn: sqlite3.Connection) -> tuple[bool, str]:
    """doctor 용 (최신인지, 설명)."""
    if distribution.brew_prefix():
        return True, brew_update_message()
    s = state(conn)
    if s["error"]:
        return False, t("확인 못 함: {why}", why=t(s["error"]))
    return (not s["behind"], notice(conn) or t("최신 ({version}, {branch})", version=current_version() or "?",
                                                branch=s["branch"] or "?"))


def check_in_background(conn: sqlite3.Connection, now: float) -> None:
    """마지막 확인이 하루를 넘었으면 따로 떠서 확인 (top·status 가 기다리지 않게). 주기 sync 가 없는 사람용."""
    if now - state(conn)["checked_at"] < CHECK_EVERY or os.environ.get("STONER_NO_UPDATE_CHECK"):
        return
    with conn:  # 동시에 여러 번 뜨지 않게 먼저 시각을 남김
        store.set_setting(conn, "update_checked_at", str(now - CHECK_EVERY + 3600))
    subprocess.Popen([sys.executable, "-m", "stoner.entry", "update", "--check", "--quiet"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def run_check(quiet: bool) -> int:
    if (prefix := distribution.brew_prefix()) and not quiet:  # 뒤에서 도는 확인(--quiet)은 아래 check 로 결과를 남김
        try:
            brew = distribution.brew_command(prefix)
            if brew is None:
                raise FileNotFoundError("brew")
            result = subprocess.run([brew, "outdated", distribution.BREW_FORMULA], capture_output=True, text=True,
                                    env={**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1"})
            # With a named formula, Homebrew exits 1 when it prints an outdated package.
            output = result.stdout.strip()
            if result.returncode and (result.returncode != 1 or not output):
                raise ValueError(result.stderr.strip() or f"brew outdated ({result.returncode})")
        except (OSError, ValueError) as exc:
            if not quiet:
                print(t("Homebrew 업데이트 확인 실패: {error}", error=exc), file=sys.stderr)
            return 1
        if not quiet:
            print(output or t("Homebrew 최신"))
        return 0
    conn = store.connect()
    result = check(conn, time.time(), force=True)
    if not quiet:
        ok, text = summary(conn)
        print(text)
    conn.close()
    return 0 if not result["error"] else 1
