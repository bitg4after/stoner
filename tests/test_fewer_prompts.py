"""원격 승인 줄이기: 작업 폴더 안 편집은 일반 버튼 (confine·remote.classify), '이 세션 30분 같은 종류 허용' (grant.py).
stoner 명령 글은 모두 이 파일 안에 (명령줄에 쓰지 않음)."""
import json
import os
import time
from pathlib import Path

import pytest

from stoner import cli, confine, grant, guard, ingress, query, remote, store
from tests.test_remote import (CHAT, OWNER, ButtonChannel, _all_sessions_from_channel, dialog, env,  # noqa: F401
                               notify, perm, press, state)


@pytest.fixture
def wt(tmp_path, monkeypatch):
    """임시 홈 아래 작업 저장소 (맨 위에 .git 폴더 — '같은 종류 허용' 의 git 판정이 받는 유일한 꼴).
    연결 worktree 는 linked_wt. 설치 폴더·데이터 폴더도 임시 홈 안. git 위치를 바꾸는 GIT_ 환경 변수는 없앰."""
    home = tmp_path / "home"
    repo = home / "code" / "app-wt" / "feature"
    (repo / "src").mkdir(parents=True)
    (repo / ".git").mkdir()
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("STONER_HOME", str(home / ".stoner"))
    return repo.resolve()


@pytest.fixture
def trusted(monkeypatch):
    """작업 세션이 고칠 수 없는 승인 저장소가 생겼다고 치고 (store.approvals_trusted) 꺼 둔 길이 그대로 도는지 봄."""
    monkeypatch.setattr(store, "approvals_trusted", lambda: True)


def classify(tool, data, cwd, work):
    return remote.classify(tool, data, str(cwd), work)


# ---------- 2단계: 작업 폴더 안 편집은 일반 버튼 ----------

@pytest.mark.parametrize("command", [
    "sed -i '' 's/old_token/new_token/' src/auth.py",
    "sed -i '' -e 's/token/tok/g' src/auth.py",
    "cat > src/token_cache.py <<'EOF'\ndef load_token(cache):\n    return cache.get('t')\nEOF",
    "mkdir -p src/secrets_view && touch src/secrets_view/__init__.py",
    "cp src/a.py src/token_b.py && mv src/token_b.py src/token_c.py",
    "grep -rn token src | head -5 > src/token_hits.txt",
    "cd src && echo '# api_key names live here' >> settings_names.py",
])
def test_worktree_only_secret_word_edits_get_normal_buttons(wt, command):
    work = [wt]
    assert remote.danger(f"Bash\n{command}", command) == remote.SECRET
    assert confine.bash(command, str(wt), work), command
    assert classify("Bash", {"command": command}, wt, work) is None


@pytest.mark.parametrize("command", [
    "uv run pytest tests/test_token.py",                      # 저장소 코드를 실행 → 하는 일을 모름
    "python3 -c 'open(\"src/token.py\", \"w\")'",            # 인터프리터
    "cp src/token.py ~/token.txt",                            # 작업 폴더 밖에 씀
    "echo x > ../other/token.txt",
    "cat ~/.ssh/id_rsa > src/token.txt",                      # 비밀값 읽기
    "sed -i 's/a/b/w /tmp/out' src/token.py",                 # sed 가 다른 파일에 씀
    "sed -i -f script.sed src/token.py",
    "echo $GITHUB_TOKEN > src/x.txt",                         # 변수
    "echo x > src/token_$(date).txt",                         # 명령 치환
    "tee src/*.token < /dev/null",                            # 셸 펼침
    "cp -t /tmp src/token.py",                                # 값을 받는 옵션
    "echo token > .git/hooks/pre-commit",                     # .git 폴더
    "echo token >> CLAUDE.md",                                # 에이전트 지시 파일
    "echo token > .env",                                      # 비밀값 파일
    "curl -s https://x/token -o src/t.txt",                   # 네트워크
    "echo token > src/a.txt &",                               # 백그라운드
    "cd /tmp ; echo token > a.txt",
    "eval 'echo token > src/a.txt'",
    "sed -i.bak -e 's/token/tok/g' src/auth.py",              # 사본 파일
    "sed --in-place=.orig 's/token/t/' src/auth.py",
    "cp -R src src_token",                                    # 재귀 복사
    "cp -a src/a.py src/token.py",
    "false || cd src && echo token > a.txt",                  # cd 가 안 돌았을 수 있음
])
def test_unknown_or_outside_effects_stay_heavy(wt, command):
    assert classify("Bash", {"command": command}, wt, [wt]) is not None, command


def test_real_secret_values_stay_masked(wt):
    for command in ("cat > src/a.py <<'EOF'\nTOKEN_TTL = 30\nEOF",           # 비밀값 대입 모양 (runask.has_secret)
                    "echo ghp_" + "a" * 36 + " > src/token.txt",
                    "echo 'Authorization: Bearer abc' > src/token.txt",
                    "sed -i 's#https://user:pw@host#x#' src/token.py"):
        assert classify("Bash", {"command": command}, wt, [wt]) == remote.SECRET, command


def test_action_categories_are_never_cleared(wt):
    assert classify("Bash", {"command": "rm src/token.py"}, wt, [wt]) == "삭제"
    assert classify("Bash", {"command": "echo token > src/a.txt && git push"}, wt, [wt]) == "push·merge"
    # 비밀값보다 뒤 순서의 분류(종료)가 같이 걸리면 그대로 무거운 길
    assert classify("Bash", {"command": "echo token > src/a.txt; pkill -f x"}, wt, [wt]) == remote.SECRET


def test_description_word_alone_does_not_hide_a_worktree_edit(wt):
    data = {"command": "sed -i '' 's/a/b/' src/auth.py", "description": "rotate token name"}
    assert remote.danger(f"Bash\n{remote.summarize('Bash', data)}", data["command"]) == remote.SECRET
    assert classify("Bash", data, wt, [wt]) is None


def test_edit_tools_inside_worktree(wt, tmp_path):
    work = [wt]
    assert classify("Edit", {"file_path": str(wt / "src/token_store.py")}, wt, work) is None
    assert classify("Write", {"file_path": "src/secret_scan.py"}, wt, work) is None
    assert classify("Write", {"file_path": str(wt / ".env")}, wt, work) == remote.SECRET
    assert classify("Write", {"file_path": str(wt / "config/credentials.json")}, wt, work) == remote.SECRET
    assert classify("Edit", {"file_path": str(tmp_path / "token.py")}, wt, work) == remote.SECRET  # 밖
    assert classify("Edit", {"file_path": str(wt / "src/token.py")}, wt, []) == remote.SECRET  # 작업 폴더 모름


def test_symlink_out_of_the_worktree_is_followed(wt, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (wt / "link").symlink_to(outside)
    assert classify("Edit", {"file_path": str(wt / "link/token.py")}, wt, [wt]) == remote.SECRET
    assert classify("Bash", {"command": "echo token > link/a.txt"}, wt, [wt]) == remote.SECRET


def _repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    return path.resolve()


def test_excluded_roots_come_from_stoner_config(wt, monkeypatch, tmp_path):
    home = Path(os.environ["HOME"])
    for bad in (home / ".stoner" / "src-checkout", home / ".claude" / "plugins" / "x", home / "Library" / "x",
                store.data_dir() / "repo", home):
        root = _repo(bad)
        assert not confine.allowed_root(root), bad
    # 설치된 checkout: stoner_home/src 링크가 가리키는 저장소
    installed = _repo(tmp_path / "installed")
    (home / ".stoner").mkdir(exist_ok=True)
    (home / ".stoner" / "src").symlink_to(installed)
    assert not confine.allowed_root(installed)
    # 지금 도는 stoner 코드의 저장소
    running = _repo(tmp_path / "running")
    (running / "src" / "stoner").mkdir(parents=True)
    monkeypatch.setattr(guard, "_code_dirs", lambda: [running / "src" / "stoner"])
    assert not confine.allowed_root(running)
    assert confine.allowed_root(wt)


def test_roots_come_only_from_the_runtime_cwd(wt, tmp_path):
    """작업 이력(session_worktree)은 도구 입력 글자에서 뽑은 경로도 담아서 쓰지 않음 — 런타임이 넘긴 cwd 만."""
    other = _repo(tmp_path / "other-repo")
    conn = store.connect()
    with conn:
        for path in (wt, other):  # 이력에 '작업함' 으로 남아 있어도
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, "
                         "worked_at) VALUES ('s9', ?, 1, 1, 1)", (str(path),))
    assert confine.roots(conn, "s9", None) == []
    assert confine.roots(conn, "s9", str(wt / "src")) == [wt]
    assert confine.roots(conn, "s9", os.environ["HOME"]) == []


def test_real_write_targets_are_checked(wt, tmp_path):
    """링크·하드링크·폴더 대상 등, 적힌 경로와 실제로 쓰는 곳이 다를 수 있는 경우."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_text("x")
    (wt / "src" / "a.py").write_text("x")
    os.link(outside / "f.txt", wt / "src" / "hard.txt")                      # 하드링크
    (wt / "src" / "soft.txt").symlink_to(outside / "f.txt")                  # 파일 링크
    (wt / "out").symlink_to(outside)                                         # 폴더 링크
    (wt / "docs").mkdir()
    (wt / "docs" / "CLAUDE.md").write_text("x")
    work = [wt]
    for command in ("echo token > src/hard.txt", "sed -i '' s/a/b/ src/hard.txt", "echo token > src/soft.txt",
                    "mv src/soft.txt src/token.txt", "cp src/a.py out", "cp docs/CLAUDE.md .", "mv docs src/token",
                    "cd out && echo token > ../token.txt"):
        assert not confine.bash(command, str(wt), work), command
    assert not confine.edit("Edit", {"file_path": str(wt / "src/hard.txt")}, str(wt), work)
    assert not confine.edit("Write", {"file_path": str(wt / "src/soft.txt")}, str(wt), work)
    (wt / "src" / "sub").mkdir()
    assert confine.bash("cp src/a.py src/sub && mv src/sub/a.py src/sub/token.py", str(wt), work)
    if os.uname().sysname == "Darwin":  # BSD sed 는 -i 다음 낱말을 사본 꼬리로 읽음
        assert not confine.bash("sed -i -e s/a/b/ src/a.py", str(wt), work)


def test_record_permission_gives_buttons_to_worktree_edit(env, wt):
    conn, calls = env
    command = "sed -i '' 's/old_token/new_token/' src/auth.py"
    calls["screen"] = dialog(command)
    ch = ButtonChannel()
    before = {r[0] for r in conn.execute("SELECT token FROM remote_ask")}
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "cwd": str(wt), "tool_input": {"command": command}}, 100.0)
    token = next(r[0] for r in conn.execute("SELECT token FROM remote_ask") if r[0] not in before)
    assert conn.execute("SELECT danger FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] is None
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert command in ch.sent[0] and ch.buttons[0][0] == [("허용", f"ra:{token}:y"), ("거부", f"ra:{token}:n")]


# ---------- 3단계: 같은 종류 허용 ----------

READ = "git log --oneline -5 src/a.py"


@pytest.mark.parametrize("command, kind", [
    (READ, "Bash: git log"),
    ("git -C src log -3", "Bash: git log"),                                  # -C 폴더는 하위 명령이 아님 (검사와 같은 해석)
    ("git --no-pager -C src show HEAD", "Bash: git show"),
    ("git --no-optional-locks status && git log -1", "Bash: git log · git status"),  # 색인을 고쳐 쓰지 않는 꼴만
    ("grep -rn old_name src | head -5", "Bash: grep · head"),
    ("cd src && git log -1", "Bash: git log"),
])
def test_bash_kinds(wt, command, kind):
    assert grant.category("Bash", {"command": command}, str(wt), [wt]) == kind


@pytest.mark.parametrize("command", [
    # 쓰기: 검사와 실행 사이에 링크·폴더가 바뀌어도 막을 수 없어 매번 확인 (2단계 일반 버튼에는 해당)
    "sed -i '' 's/old_name/new_name/' src/a.py", "cd src && cp a.py b.py", "grep -n x src/a.py > src/hits.txt",
    "git log > src/log.txt", "cat > src/a.py <<'EOF'\nx\nEOF", "touch src/x", "mkdir src/d", "git log | tee src/x",
    "git diff >> src/a.patch",
    # 코드를 실행 → 하는 일을 확정할 수 없어 매번 확인
    "uv run pytest -q", "uv run pytest -q tests/a.py | tail -5", "make build", "npm test", "cargo test",
    "git -c core.pager=x log",
    "python3 -c 'print(1)'", "bash -c 'make'", "echo make | sh", "xargs make", "sudo make", "rm -rf build",
    "curl -X POST https://x", "git push", "make $TARGET", "./run.sh", "make orders", "npm run trade",
    "env X=1 make", "stoner status", "herdr pane send-text x y", "echo $(id)", "sed -i '' s/a/b/ ~/.zshrc",
    "cp a.txt ~/.zshrc", "find . -name x -exec make {} ;", "git config core.pager less", "ln -s a b",
    "echo x > CLAUDE.md", "grep x src/a.py > /tmp/out", "sort -o ~/.zshrc src/a.py", "cat src/a.py | tee ~/.zshrc",
    "echo x > src/a.py &",
    # git 색인(.git/index)을 고쳐 쓸 수 있음
    "git status", "git status --short", "git diff", "git --no-optional-locks diff", "git describe --dirty",
    # 작업 폴더 밖을 읽음 (cd·git -C·인자 경로·< 입력)
    "cd .. && git log -1", "git -C .. log -1", "git -C /etc log -1", "cat /etc/hosts", "grep -n x ../other/a.py",
    "head -3 < /etc/hosts", "ls ..", "grep --file=/etc/hosts x src/a.py",
])
def test_never_grantable_bash(wt, command):
    assert grant.category("Bash", {"command": command}, str(wt), [wt]) is None, command


def test_git_grant_checks_where_git_actually_reads(wt, tmp_path):
    """git 은 이어지는 -C 를 앞의 -C 에 이어 붙이고, 도는 폴더에서 위로 저장소를 찾음 → 그 저장소가 작업 폴더 자신의 것이어야 함."""
    assert grant.category("Bash", {"command": "git -C src log -1"}, str(wt), [wt]) == "Bash: git log"
    assert grant.category("Bash", {"command": "git -C src -C ../.. log -1"}, str(wt), [wt]) is None
    # worktree 안 하위 저장소 (.git 파일이 다른 git 폴더를 가리킴)
    sub = wt / "src" / "sub"
    sub.mkdir()
    (sub / ".git").write_text(f"gitdir: {tmp_path / 'other.git'}")
    for command in ("git -C src/sub log -1", "cd src/sub && git log -1", "git -C src -C sub log -1"):
        assert grant.category("Bash", {"command": command}, str(wt), [wt]) is None, command
    # 저장소가 아닌 작업 폴더: git 이 위로 올라가 바깥 저장소를 읽음
    outer = tmp_path / "outer"
    plain = outer / "plain"
    (outer / ".git").mkdir(parents=True)
    plain.mkdir()
    plain = plain.resolve()
    assert grant.category("Bash", {"command": "git log -1"}, str(plain), [plain]) is None
    assert grant.category("Bash", {"command": "grep -n x a.py"}, str(plain), [plain]) == "Bash: grep"


def test_git_grant_follows_c_chain_like_git(wt):
    """-C 값은 앞의 -C 기준, 하위 명령 뒤 경로는 git 이 도는 폴더 기준 (셸 cwd 기준이 아님)."""
    (wt / "src" / "a.py").write_text("x\n")
    ok = ("git -C src -C .. log -1", "git -C src log -1 -- a.py", "git -C src -C .. log -1 -- src/a.py")
    for command in ok:
        assert grant.category("Bash", {"command": command}, str(wt), [wt]) == "Bash: git log", command
    # 중간에 밖을 거침 · -C 폴더 기준으로 밖을 가리키는 경로
    for command in ("git -C .. -C feature log -1", "git -C src log -1 -- ../../x"):
        assert grant.category("Bash", {"command": command}, str(wt), [wt]) is None, command


def _bare_dir(base: Path, name: str) -> Path:
    """임시 홈 아래 빈 작업 폴더 (.git 은 테스트가 만듦)."""
    r = base / "home" / "code" / name
    (r / "src").mkdir(parents=True)
    return r


def test_git_grant_only_for_plain_repo_without_redirects(wt, tmp_path, monkeypatch):
    """git 을 흉내 내지 않음: 맨 위 진짜 .git 폴더 + commondir·config.worktree 없음 + config 에 core.worktree·include 없음
    + GIT_ 환경 변수 없음일 때만. 연결 worktree 와 유효 경로를 확인할 수 없는 저장소는 모두 아님."""
    command = {"command": "git log -1"}
    assert grant.category("Bash", command, str(wt), [wt]) == "Bash: git log"
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other.git"))
    assert grant.category("Bash", command, str(wt), [wt]) is None
    monkeypatch.delenv("GIT_DIR")

    # 연결 worktree (git worktree add 와 같은 양방향 연결이어도)
    linked = _bare_dir(tmp_path, "linked")
    gd = tmp_path / "home" / "code" / "app" / ".git" / "worktrees" / "linked"
    gd.mkdir(parents=True)
    (linked / ".git").write_text(f"gitdir: {gd}")
    (gd / "gitdir").write_text(f"{linked / '.git'}\n")
    (gd / "commondir").write_text("../..\n")
    # .git 폴더지만 경로를 바꾸는 것: commondir · config.worktree · core.worktree · include
    redirected = {
        "common": lambda d: (d / "commondir").write_text("../../elsewhere/.git\n"),
        "wtconf": lambda d: (d / "config.worktree").write_text("[core]\n"),
        "coreworktree": lambda d: (d / "config").write_text("[core]\n\tworktree = /somewhere/else\n"),
        "include": lambda d: (d / "config").write_text('[includeIf "gitdir:~/"]\n\tpath = ~/x.inc\n'),
    }
    cases = [linked]
    for name, make in redirected.items():
        r = _bare_dir(tmp_path, name)
        (r / ".git").mkdir()
        make(r / ".git")
        cases.append(r)
    for r in cases:
        r = r.resolve()
        assert grant.category("Bash", command, str(r), [r]) is None, r.name
    # 평범한 설정은 됨
    ok = _bare_dir(tmp_path, "ok")
    (ok / ".git").mkdir()
    (ok / ".git" / "config").write_text("[core]\n\tbare = false\n[extensions]\n\tworktreeConfig = false\n")
    ok = ok.resolve()
    assert grant.category("Bash", command, str(ok), [ok]) == "Bash: git log"


def test_undecodable_git_metadata_is_not_grantable_and_request_is_still_recorded(wt, tmp_path, env):
    """gitdir·commondir·config 를 utf-8 로 못 풀어도 예외로 끝나지 않음: 허용 대상이 아닐 뿐, 일반 권한 요청은 기록됨."""
    conn, _ = env
    bad = _bare_dir(tmp_path, "bad")
    (bad / ".git").write_bytes(b"gitdir: \xff\xfe\n")
    bad_conf = _bare_dir(tmp_path, "badconf")
    (bad_conf / ".git").mkdir()
    (bad_conf / ".git" / "config").write_bytes(b"[core]\n\t\xff = 1\n")
    for r in (bad.resolve(), bad_conf.resolve()):
        assert grant.category("Bash", {"command": "git log -1"}, str(r), [r]) is None, r.name
        with conn:
            token = remote.record_permission(conn, "s1", {"tool_name": "Bash", "cwd": str(r),
                                                          "tool_input": {"command": "git log -1"}}, 100.0)
        assert conn.execute("SELECT state, grant_kind FROM remote_ask WHERE token = ?", (token,)).fetchone() \
            == ("recorded", None)


def test_other_kinds(wt):
    # 파일 편집은 쓰기 (실행 시점 경로를 강제할 수 없음) → 매번 확인
    assert grant.category("Edit", {"file_path": str(wt / "src/a.py")}, str(wt), [wt]) is None
    assert grant.category("Write", {"file_path": str(wt / "src/a.py")}, str(wt), [wt]) is None
    # 같은 호스트·같은 도구라도 경로·인자마다 효과가 달라 매번 확인
    assert grant.category("WebFetch", {"url": "https://docs.example.com/a"}, str(wt), [wt]) is None
    assert grant.category("mcp__notes__search", {}, str(wt), [wt]) is None
    assert grant.category("mcp__stoner__send", {}, str(wt), [wt]) is None
    assert grant.category("ExitPlanMode", {"plan": "x"}, str(wt), [wt]) is None


def test_covers_is_subset_for_bash_and_exact_otherwise():
    assert grant.covers("Bash: git diff · git status", "Bash: git status")
    assert not grant.covers("Bash: git status", "Bash: git diff · git status")
    assert not grant.covers("Bash: git log", "Edit: /x")


def _pre(command, sid="s1", cwd="/tmp", tool="Bash", data=None):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd),
                       "tool_input": data if data is not None else {"command": command}})
    return json.loads(out)["hookSpecificOutput"] if out else None


def _away(conn, wt, command=READ, presses=(("g", True, CHAT),), agent="codex"):
    """자리 비움 모드(hook 이 그 요청 token 을 기다림)에서 권한 요청을 돌리며 presses 를 차례로 누름.
    (hook 결정, 채널, token). presses: (고른 것, 게시 글 ID 를 붙일지, 대화)."""
    with conn:
        store.set_setting(conn, remote.AWAY, "on")
        # 기존 읽기 전용 자동 허용(임시 경로에 'stoner' 가 들면 켜짐)이 grant 판정을 가리지 않게
        store.set_setting(conn, guard.FAST_READ, "off")
    now = time.time()
    clock, ch, seen = [now], ButtonChannel(), {}

    def sleep(sec):
        clock[0] += sec
        if clock[0] - now == 2:
            remote.flush(conn, ch, clock[0], CHAT)
        for i, (choice, with_ext, chat) in enumerate(presses):
            if clock[0] - now == 3 + i:
                tok, ext = conn.execute("SELECT token, external_id FROM remote_ask ORDER BY created_at DESC LIMIT 1").fetchone()
                seen["token"] = tok
                press(conn, ch, f"ra:{tok}:{choice}", ext if with_ext else None, clock[0], chat=chat)

    out = remote.handle_hook(agent, {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                     "cwd": str(wt), "tool_input": {"command": command}},
                             now, sleep=sleep, clock=lambda: clock[0])
    return (json.loads(out)["hookSpecificOutput"]["decision"] if out else None), ch, seen.get("token")


def test_untrusted_store_turns_off_db_based_approvals(wt, env):
    """기본(store.approvals_trusted False): Codex 자리 비움은 채널 답(DB 행)을 기다리지 않고 Codex 확인 창에 맡기고,
    '같은 종류 허용' 버튼도 없고, DB 에 직접 쓴 허용 행도 쓰지 않음. hook 입력만 보고 정하는 거부는 그대로."""
    conn, calls = env
    assert not store.approvals_trusted()
    d, ch, _ = _away(conn, wt)
    assert d is None and ch.sent == [] and ch.buttons == []                     # 기다리지 않음 · 채널에 버튼 없음
    assert conn.execute("SELECT state FROM remote_ask").fetchall() == [("skipped",)]
    assert conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)
    d, _, _ = _away(conn, wt, command="rm -rf build")
    assert d["behavior"] == "deny"                                             # 위험 작업 거부는 그대로
    now = time.time()
    with conn:  # 작업 세션이 DB 에 직접 쓴 허용 행
        conn.execute("INSERT INTO remote_grant (session_id, category, granted_by, token, created_at, expires_at, root) "
                     "VALUES ('s1', 'Bash: git log', 'telegram:1', 'tok', ?, ?, ?)", (now, now + 600, str(wt)))
    assert _pre(READ, cwd=wt) is None and not grant.enabled(conn)
    row = {"kind": "permission", "grant_kind": "Bash: git log", "grant_root": str(wt), "danger": None, "truncated": 0,
           "mode": "away", "session_id": "s1"}
    assert not remote._grantable(conn, row)


def test_grant_is_bound_to_the_worktree_it_was_given_in(wt, env, trusted, tmp_path):
    conn, calls = env
    _away(conn, wt)
    assert conn.execute("SELECT root FROM remote_grant").fetchone() == (str(wt),)
    assert _pre(READ, cwd=wt)["permissionDecision"] == "allow"
    other = _repo(tmp_path / "home" / "code" / "other")
    (other / "src").mkdir()
    assert _pre(READ, cwd=other) is None                                       # 같은 세션·같은 종류라도 다른 저장소
    assert _pre("git -C .. log -1", cwd=wt) is None                           # 밖을 읽음


def test_grant_button_allows_and_auto_allows_same_kind(wt, env, trusted):
    conn, calls = env
    d, ch, token = _away(conn, wt)
    assert d == {"behavior": "allow"} and calls["keys"] == []                # hook 결정으로 그 요청만 허용 (키 입력 없음)
    assert ch.buttons[0][1] == [("이 세션 30분 같은 종류 허용", f"ra:{token}:g")]
    assert "자동 허용" in ch.answers[0] and "Bash: git log" in ch.answers[0]
    row = conn.execute("SELECT session_id, category, granted_by, token, expires_at - created_at FROM remote_grant").fetchone()
    assert row == ("s1", "Bash: git log", f"telegram:{OWNER}", token, 1800.0)
    out = _pre("git log -3 src/b.py | head -3", cwd=wt)
    assert out["permissionDecision"] == "allow"
    # 에이전트에게는 종류·누른 사람을 보이지 않음
    assert "git" not in out["permissionDecisionReason"] and OWNER not in out["permissionDecisionReason"]
    assert _pre("git log -3 > src/out.txt", cwd=wt) is None                  # 같은 이름이라도 쓰기
    assert _pre("git diff", cwd=wt) is None                                   # 다른 종류
    assert _pre("uv run pytest -q", cwd=wt) is None                           # 코드 실행
    assert _pre("git log -1; rm -rf /tmp/x", cwd=wt) is None                  # 위험 분류
    assert _pre("git log -1", sid="s2", cwd=wt) is None                       # 다른 세션
    multi = "git log -1\n\ngit log -2 src/a.py"                                # 빈 줄이 든 명령
    assert _pre(multi, cwd=wt)["permissionDecision"] == "allow"
    log = (store.db_path().parent / grant.LOG).read_text()
    assert "grant#1" in log and f"by telegram:{OWNER}" in log and "git log -3 src/b.py | head -3" in log
    assert log.count("\n") == 2 and json.dumps(multi) in log                  # 줄바꿈까지 한 줄 안에 그대로
    assert "git log -3 src/b.py" in grant.channel_command(conn, "log", time.time())


def test_no_auto_allow_when_the_audit_log_cannot_be_written(wt, env, trusted):
    conn, calls = env
    _away(conn, wt)
    (store.db_path().parent / grant.LOG).mkdir()                              # 쓸 수 없게
    assert _pre(READ, cwd=wt) is None


def test_terminal_mode_never_offers_or_accepts_a_grant(wt, env, trusted):
    """터미널 모드는 화면 글자로 창을 고르고 키를 넣음 → 그 창이 채널 요청과 같다는 런타임 보장이 없어 grant 없음."""
    conn, calls = env
    calls["screen"] = dialog(READ)
    ch = ButtonChannel()
    before = {r[0] for r in conn.execute("SELECT token FROM remote_ask")}
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "cwd": str(wt), "tool_input": {"command": READ}}, 100.0)
    token = next(r[0] for r in conn.execute("SELECT token FROM remote_ask") if r[0] not in before)
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert len(ch.buttons[0]) == 1                                           # 허용·거부만
    press(conn, ch, f"ra:{token}:g", f"{CHAT}:901", 110.0)                  # 만든 버튼 데이터도 거절
    assert ch.answers == ["이미 처리됐거나 만료됨"] and calls["keys"] == []
    assert conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)
    press(conn, ch, f"ra:{token}:y", f"{CHAT}:901", 111.0)                  # 허용 버튼은 그대로
    assert calls["keys"] == [("send", "--force", "--surface", "SURF", "1")]


def test_reissued_button_has_no_grant_row(wt, env):
    conn, calls = env
    calls["screen"] = dialog(READ)
    before = {r[0] for r in conn.execute("SELECT token FROM remote_ask")}
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "cwd": str(wt), "tool_input": {"command": READ}}, 100.0)
    token = next(r[0] for r in conn.execute("SELECT token FROM remote_ask") if r[0] not in before)
    with conn:
        new = remote.reissue(conn, remote._rows(conn, "token = ?", (token,))[0], 200.0)
    assert conn.execute("SELECT grant_kind FROM remote_ask WHERE token = ?", (new,)).fetchone() == (None,)


def test_grant_needs_posted_message_id(wt, env, trusted):
    conn, calls = env
    d, ch, _ = _away(conn, wt, presses=(("g", False, CHAT), ("y", True, CHAT)))
    assert ch.answers[0] == "이미 처리됐거나 만료됨"                         # 게시한 글 ID 없는 콜백
    assert d == {"behavior": "allow"}                                         # 허용 버튼은 그대로
    assert conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)


def test_grant_expires_and_can_be_cleared(wt, env, capsys, monkeypatch, trusted):
    conn, calls = env
    now = time.time()
    _away(conn, wt)
    assert _pre(READ, cwd=wt)["permissionDecision"] == "allow"
    assert "자동 허용 중" in remote.pending(conn, now + 30)
    monkeypatch.setattr("sys.argv", ["stoner", "grant", "--clear"])
    cli.main()
    assert "1" in capsys.readouterr().out
    assert _pre(READ, cwd=wt) is None
    assert "자동 허용 중" not in remote.pending(conn, now + 30)
    with conn:
        conn.execute("UPDATE remote_grant SET revoked_at = NULL, expires_at = ?", (now - 1,))
    assert _pre(READ, cwd=wt) is None


def test_grant_follows_multi_step_continued_sessions(wt, env, trusted):
    conn, calls = env
    _away(conn, wt)
    with conn:  # s0 → s0b → s1 (중간 ID 가 남은 두 단계 이력)
        for sid, nxt in (("s0", "s0b"), ("s0b", "s1")):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, continued_in) "
                         "VALUES (?, 'claude', 1, 1, ?)", (sid, nxt))
    assert store.session_chain(conn, "s0") == ["s0", "s0b", "s1"]
    assert _pre(READ, sid="s0", cwd=wt)["permissionDecision"] == "allow"


def test_channel_grant_command_lists_and_clears(wt, env, trusted):
    conn, calls = env
    now = time.time()
    _away(conn, wt)
    m = lambda text: ingress.Inbound("telegram", f"m{text}", CHAT, OWNER, "me", text, None, False, True)  # noqa: E731
    done = ingress.ingest(conn, [m("/grant")], "1", "telegram", now + 30)
    assert "Bash: git log" in done[0][1].reply
    done = ingress.ingest(conn, [m("/grant clear")], "2", "telegram", now + 31)
    assert "1" in done[0][1].reply and _pre(READ, cwd=wt) is None


def test_grantable_only_in_away_mode_and_not_for_dispatcher_guarded_or_off(env, trusted):
    conn, _ = env
    row = {"kind": "permission", "grant_kind": "Bash: git log", "grant_root": "/w", "danger": None, "truncated": 0,
           "mode": "away", "session_id": "s1"}
    assert remote._grantable(conn, row)
    assert not remote._grantable(conn, {**row, "grant_root": None})            # 판정한 작업 폴더가 없음
    for mode in (None, "away-key"):                                           # 터미널 키 입력 (Claude 자리 비움 포함)
        assert not remote._grantable(conn, {**row, "mode": mode})
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 's1', 1)")
    assert not remote._grantable(conn, row)
    with conn:
        conn.execute("DELETE FROM session_role")
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    assert not remote._grantable(conn, row)
    with conn:
        conn.execute("DELETE FROM session_guard")
        store.set_setting(conn, grant.ENABLED, "off")
    assert not remote._grantable(conn, row)


def test_code_running_prompt_has_no_grant_button(env):
    conn, calls = env
    ch = ButtonChannel()
    token = perm(conn, 100.0)                                                # uv run pytest -q
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert len(ch.buttons[0]) == 1 and conn.execute("SELECT grant_kind FROM remote_ask WHERE token = ?",
                                                    (token,)).fetchone() == (None,)


def test_guarded_or_dispatcher_session_ignores_live_grant(wt, env, trusted):
    conn, calls = env
    _away(conn, wt)
    with conn:
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    assert _pre(READ, cwd=wt) is None
    with conn:
        conn.execute("DELETE FROM session_guard")
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 's1', 1)")
    assert _pre(READ, cwd=wt) is None


def test_grant_button_from_other_chat_makes_no_grant(wt, env, trusted):
    conn, calls = env
    _away(conn, wt, presses=(("g", True, "999"), ("y", True, CHAT)))
    assert conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)


def test_risky_prompt_has_no_grant_button(env):
    conn, calls = env
    ch = ButtonChannel()
    token = perm(conn, 100.0, data={"command": "rm -rf build"})
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert ch.buttons == [] and conn.execute("SELECT grant_kind FROM remote_ask WHERE token = ?",
                                             (token,)).fetchone() == (None,)


def test_grants_are_not_readable_with_stoner_query():
    assert "remote_grant" not in query.TABLES and "remote_ask" not in query.TABLES


def test_grant_minutes_setting_is_capped(env):
    conn, _ = env
    with conn:
        store.set_setting(conn, grant.MINUTES, "999")
    assert grant.seconds(conn) == 1800 and grant.label(conn) == "이 세션 30분 같은 종류 허용"
    with conn:
        store.set_setting(conn, grant.MINUTES, "10")
    assert grant.seconds(conn) == 600 and "10분" in grant.label(conn)
