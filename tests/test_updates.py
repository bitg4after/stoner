import subprocess

import pytest

from stoner import lifecycle, report, store, updates


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def src(tmp_path, monkeypatch):
    """원격(origin) + 설치된 checkout. stoner 소스는 레포 안 하위 폴더 packages/stoner (모노레포 배치)."""
    monkeypatch.delenv("STONER_NO_UPDATE_CHECK", raising=False)
    # TMPDIR may be inside a checkout. Discover fixture clones, never the enclosing repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent.resolve()))
    origin, work, installed = tmp_path / "origin.git", tmp_path / "work", tmp_path / "installed"
    git("init", "-q", "--bare", "-b", "prod", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    (work / "packages/stoner").mkdir(parents=True)
    (work / "packages/stoner/pyproject.toml").write_text('[project]\nname = "stoner"\nversion = "0.1.1"\n')
    git("add", ".", cwd=work)
    git("commit", "-qm", "init", cwd=work)
    git("push", "-q", "origin", "HEAD:prod", cwd=work)
    git("clone", "-q", "-b", "prod", str(origin), str(installed), cwd=tmp_path)
    monkeypatch.setattr(lifecycle, "SRC", installed / "packages/stoner")
    return work


def push(work, path, text, msg):
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(text)
    git("add", ".", cwd=work)
    git("commit", "-qm", msg, cwd=work)
    git("push", "-q", "origin", "HEAD:prod", cwd=work)


def test_only_stoner_changes_count_and_version_is_read(src):
    conn = store.connect()
    assert updates.check(conn, 1000.0)["behind"] == 0 and updates.notice(conn) is None
    push(src, "dags/other.py", "x", "다른 폴더 변경")
    assert updates.check(conn, 1000.0, force=True)["behind"] == 0  # stoner 가 아닌 변경은 알리지 않음
    push(src, "packages/stoner/pyproject.toml", '[project]\nname = "stoner"\nversion = "0.1.2"\n', "release")
    r = updates.check(conn, 1000.0, force=True)
    assert r["behind"] == 1 and r["version"] == "0.1.2" and r["branch"] == "origin/prod"
    assert updates.notice(conn) == "업데이트 있음 0.1.1 → 0.1.2 · stoner update"
    assert updates.summary(conn) == (False, "업데이트 있음 0.1.1 → 0.1.2 · stoner update")


def test_checks_at_most_once_a_day(src):
    conn = store.connect()
    updates.check(conn, 1000.0)
    push(src, "packages/stoner/a.py", "x", "change")
    assert updates.check(conn, 1000.0 + 3600)["behind"] == 0  # 하루 안이면 저장된 값
    assert updates.check(conn, 1000.0 + updates.CHECK_EVERY)["behind"] == 1


def test_same_version_shows_change_count(src):
    conn = store.connect()
    push(src, "packages/stoner/a.py", "x", "fix")
    updates.check(conn, 1000.0, force=True)
    assert updates.notice(conn) == "업데이트 있음 (변경 1개) · stoner update"


def test_failures_are_recorded_not_raised(tmp_path, monkeypatch, src):
    conn = store.connect()
    installed = lifecycle.SRC.parent.parent
    git("remote", "set-url", "origin", str(tmp_path / "nowhere.git"), cwd=installed)
    r = updates.check(conn, 1000.0, force=True)
    assert r["error"] and updates.notice(conn) is None and updates.summary(conn)[0] is False
    monkeypatch.setattr(lifecycle, "SRC", tmp_path)  # git checkout 아님
    assert updates.check(conn, 1000.0, force=True)["error"] == "소스가 git checkout 이 아님"


def test_mark_updated_clears_notice(src):
    conn = store.connect()
    push(src, "packages/stoner/a.py", "x", "fix")
    updates.check(conn, 1000.0, force=True)
    updates.mark_updated(conn, 2000.0)
    assert updates.notice(conn) is None


def test_status_shows_notice(src, tmp_path):
    conn = store.connect()
    push(src, "packages/stoner/a.py", "x", "fix")
    updates.check(conn, 1000.0, force=True)
    assert "↑ 업데이트 있음" in report.status(conn, 2000.0, str(tmp_path))


def test_no_update_check_env_skips_network(src, monkeypatch):
    monkeypatch.setenv("STONER_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(updates, "_git", lambda *a, **k: pytest.fail("git 을 부르면 안 됨"))
    updates.check(store.connect(), 1000.0, force=True)


# ---------- update_channel=release: 서명 확인한 태그만 (보안 #22) ----------

def keypair(tmp_path, name):
    key = tmp_path / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)], check=True)
    return key, f't@t namespaces="git" {(tmp_path / f"{name}.pub").read_text().strip()}\n'


def tag(work, name, key=None):
    signed = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "tag", "-s"] if key else ["tag", "-a"]
    git(*signed, name, "-m", name, cwd=work)
    git("push", "-q", "origin", name, cwd=work)


@pytest.fixture
def release(src, tmp_path):
    """설치된 사본에 서명자 목록(owner 키)이 있고 update_channel=release."""
    key, line = keypair(tmp_path, "owner")
    push(src, "packages/stoner/scripts/allowed_signers", line, "서명자 목록")
    subprocess.run(["git", "-C", str(lifecycle.SRC), "pull", "-q"], check=True)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "update_channel", "release")
    return src, key, conn


def head():
    return subprocess.run(["git", "-C", str(lifecycle.SRC), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def test_release_channel_refuses_unsigned_tag(release):
    work, _, conn = release
    before = head()
    push(work, "packages/stoner/a.py", "x", "새 기능")
    tag(work, "v0.2.0")
    got, why = lifecycle.fetch_update(conn)
    assert got is None and "SSH 서명 없음" in why and head() == before
    assert updates.check(conn, 1e9, force=True)["error"]


def test_release_channel_takes_tag_signed_by_installed_signer(release):
    work, key, conn = release
    push(work, "packages/stoner/a.py", "x", "새 기능")
    tag(work, "v0.2.0", key)
    push(work, "packages/stoner/b.py", "y", "태그 뒤 커밋")  # 브랜치 끝이 아니라 태그까지만
    assert updates.check(conn, 1e9, force=True)["behind"] == 1
    before = head()
    got, why = lifecycle.fetch_update(conn)
    assert (got, why) == (before, None) and (lifecycle.SRC / "a.py").exists() and not (lifecycle.SRC / "b.py").exists()


def test_release_channel_ignores_signer_list_changed_upstream(release, tmp_path):
    work, _, conn = release
    attacker, line = keypair(tmp_path, "attacker")
    push(work, "packages/stoner/scripts/allowed_signers", line, "서명자 바꿈")
    tag(work, "v0.3.0", attacker)
    before = head()
    got, why = lifecycle.fetch_update(conn)
    assert got is None and "서명자 목록" in why and head() == before


def test_main_channel_follows_branch_and_shows_executed_code_changes(src, monkeypatch, capsys):
    conn = store.connect()
    push(src, "packages/stoner/native/src/x.rs", "fn x() {}", "Rust 변경")
    monkeypatch.setattr(lifecycle.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    before = head()
    assert lifecycle.fetch_update(conn) == (None, "받지 않음") and head() == before
    assert "! native/src/x.rs" in capsys.readouterr().out
    monkeypatch.setattr(lifecycle.sys.stdin, "isatty", lambda: False)  # 터미널이 아니면 보여 주고 받음
    assert lifecycle.fetch_update(conn) == (before, None) and (lifecycle.SRC / "native/src/x.rs").exists()


def test_homebrew_checks_release_tags_and_dispatcher_hears_once_a_day(tmp_path, monkeypatch):
    from stoner import distribution, top

    monkeypatch.delenv("STONER_NO_UPDATE_CHECK", raising=False)
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", str(origin), cwd=tmp_path)
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    push_tags = lambda *tags: [git("tag", tag, cwd=work) for tag in tags] and git("push", "-q", "--tags", "origin", cwd=work)  # noqa: E731
    (work / "x").write_text("x")
    git("add", ".", cwd=work)
    git("commit", "-qm", "x", cwd=work)
    push_tags("v0.2.5", "v0.2.10", "v0.3.0-rc1", "other")
    monkeypatch.setattr(lifecycle, "STANDALONE_URL", str(origin))
    monkeypatch.setattr(distribution, "brew_prefix", lambda: tmp_path)
    monkeypatch.setattr(updates, "current_version", lambda: "0.2.9")
    conn = store.connect()
    assert updates.check(conn, 1000.0, force=True)["version"] == "0.2.10"
    assert updates.notice(conn) == "업데이트 있음 0.2.9 → 0.2.10 · stoner update"
    assert "🎁 업데이트 있음" in top.frame(conn, 1000.0, "/r")[0].items[0].text

    now = 10.0 ** 6
    assert not updates.notify_dispatcher(conn, now)  # dispatcher 를 안 쓰면 보내지 않음
    with conn:
        store.set_setting(conn, "dispatcher_command", "claude")
    assert updates.notify_dispatcher(conn, now + 0.811501) and not updates.notify_dispatcher(conn, now + 3600)
    assert store.get_setting(conn, updates.NOTIFIED, "") == "1000000"  # SessionStart hook 과 같은 정수 초 (#463)
    assert updates.notify_dispatcher(conn, now + updates.CHECK_EVERY)
    bodies = [row[0] for row in conn.execute("SELECT body FROM message WHERE to_value = 'dispatcher'")]
    assert len(bodies) == 2 and bodies[0].startswith("🎁 업데이트 있음 0.2.9 → 0.2.10")

    monkeypatch.setattr(updates, "current_version", lambda: "0.2.10")
    assert updates.check(conn, 1000.0, force=True)["behind"] == 0 and updates.notice(conn) is None
