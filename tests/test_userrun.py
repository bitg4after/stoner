"""사용자 승인 원격 실행 (docs/spec/user-run-v1.md): 등록 → 승인 전용 대화 알림 → 사용자 코드 입력 → listen 이 실행.
위협별 확인: 에이전트가 스스로 실행 못 함, 등록 뒤 바꿔치기, 재사용, 채널 위장, DB 조작."""
import contextlib
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from stoner import cli, hook, ingress, mailbox, rerun, store, userrun
from stoner.channels import ChannelError, Inbound

OWNER, OTHER, STRANGER = "111", "222", "999"
DM, RUN_CHAT, OTHER_GROUP = "55", "-900", "-777"
T0 = 1000.0
quiet = lambda *_: None  # noqa: E731


class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.queue: list[Inbound] = []
        self.sent: list[tuple[str, str, str | None]] = []
        self.files: list[list[str]] = []
        self.edits: list[tuple[str, str, str]] = []
        self.docs: list[tuple[str, str, bytes]] = []  # send_document 로 받은 (대화, 이름, 바이트)
        self.members = 2                               # 승인 전용 대화 인원 (봇 + 사용자)
        self.fail = self.crowd_fail = False
        self.on_reply = None                           # 글을 보낼 때마다 부를 것 (보내는 사이에 끼어드는 프로세스 흉내)
        self._next = 900

    def receive(self, cursor, timeout):
        items, self.queue = self.queue, []
        return items, str(int(cursor or 0) + len(items))

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        if self.fail:
            raise ChannelError("down")
        self.sent.append((thread_ref, text, reply_to_ext))
        self.files.append(list(files))
        self._next += 1
        if self.on_reply:
            self.on_reply()
        return f"{thread_ref}:{self._next}"

    def send_document(self, thread_ref, name, data):
        if self.fail:
            raise ChannelError("down")
        self.docs.append((thread_ref, name, bytes(data)))
        self._next += 1
        return f"{thread_ref}:{self._next}"

    def member_count(self, thread_ref):
        if self.crowd_fail:
            raise ChannelError("down")
        return self.members

    def edit_message(self, thread_ref, external_id, text):
        self.edits.append((thread_ref, external_id, text))


@pytest.fixture(autouse=True)
def _fresh_listen():
    userrun.reset()
    yield
    userrun.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", f"{OWNER},{OTHER}")
        store.set_setting(conn, "telegram_chat", DM)
        for key, value in {"run_enabled": "on", "run_chat": f"telegram:{RUN_CHAT}", "run_dirs": str(scripts),
                           "run_allowed_users": OWNER}.items():
            store.set_setting(conn, key, value)
            store.approve_setting(conn, key)  # 사람이 터미널에서 승인한 것과 같음
    hook.handle("claude", {"session_id": "agent-1", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    return SimpleNamespace(conn=conn, ch=FakeChannel(), scripts=scripts, tmp=tmp_path, mark=tmp_path / "mark")


def script(env, name="job.sh", body=None, mode=0o700) -> Path:
    p = env.scripts / name
    p.write_text("#!/bin/sh\n" + (body if body is not None else f"echo ran >> {env.mark}\necho hello\n"))
    p.chmod(mode)
    return p


def register(env, path, summary="서버 작업 2-4", now=T0, requester="agent-1", **kw) -> str:
    with env.conn:
        return userrun.request(env.conn, str(path), summary, requester, now, **kw)


def group(n, text, author=OWNER, chat=RUN_CHAT, **kw) -> Inbound:
    return Inbound("telegram", f"{chat}:{n}", chat, author, "me", text, None, kw.pop("forwarded", False), False, **kw)


def dm(n, text, author=OWNER, **kw) -> Inbound:
    return Inbound("telegram", f"{DM}:{n}", DM, author, "me", text, None, kw.pop("forwarded", False), True, **kw)


def ingest(env, *items, now=T0):
    env.ch.queue.extend(items)
    got, cursor = env.ch.receive(ingress.get_cursor(env.conn, "telegram"), 0)
    done = ingress.ingest(env.conn, got, cursor, "telegram", now)
    ingress._reply_direct(env.ch, done, log=quiet, conn=env.conn)
    return done


def announce(env, now=T0) -> str:
    """listen 관리 흐름 한 회차 → 승인 전용 대화에 올라온 코드."""
    userrun.flush(env.conn, env.ch, now, log=quiet)
    return re.search(r"/run (\d{6})", env.ch.sent[-1][1]).group(1)


def type_code(env, code, n=1, now=T0, text=None, **kw):
    (m, r), = ingest(env, group(n, text or f"/run {code}", **kw), now=now)
    return m, r


def execute(env, m, r) -> str:
    return userrun.execute(env.conn, env.ch, r.run, m.external_id, log=quiet)


def row(env, run_id) -> dict:
    return userrun._rows(env.conn, "id = ?", (run_id,))[0]


def ran(env) -> int:
    return len(env.mark.read_text().splitlines()) if env.mark.exists() else 0


def told(env, sid="agent-1") -> list[str]:
    return [r[0] for r in env.conn.execute(
        "SELECT body FROM message WHERE sender = 'stoner' AND to_type = 'session' AND to_value = ? ORDER BY rowid", (sid,))]


def routed_to_model(env) -> int:
    """우편함으로 넘어간 채널 말 (dispatcher·세션이 보게 되는 것)."""
    return env.conn.execute("SELECT COUNT(*) FROM message WHERE sender LIKE 'external:%'").fetchone()[0]


# ---------- 기본 흐름 ----------

def test_request_announce_approve_run(env):
    path = script(env)
    run_id = register(env, path)
    assert row(env, run_id)["state"] == "requested" and ran(env) == 0
    code = announce(env)
    posts = [s for s in env.ch.sent if s[0] == RUN_CHAT]
    assert len(posts) == 2 and all(s[0] == RUN_CHAT for s in env.ch.sent)  # 승인 전용 대화에만
    head = posts[0][1]
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert str(path.resolve()) in head and sha[:16] in head and "에이전트 주장 (확인 안 됨): 서버 작업 2-4" in head
    assert "echo hello" in head and code not in head  # 내용은 보여 주고 코드는 마지막 글에만
    assert "등록한 쪽 (스스로 적은 값, 확인 안 됨)" in head and f"실행: `/bin/sh` · 작업 폴더 `{env.scripts.resolve()}`" in head
    assert f"PATH `{userrun.RUN_PATH}`" in head and "⚙️ 지금 설정" in head  # listen 이 뜬 뒤 첫 요청: 허용 폴더·승인 사용자
    assert env.ch.docs == [(RUN_CHAT, "job.sh", path.read_bytes())]  # 첨부 = 메모리의 내용 그대로
    assert env.ch.files == [[], []]  # 디스크의 파일을 경로로 보내지 않음
    assert row(env, run_id)["state"] == "announced" and ran(env) == 0

    m, r = type_code(env, code)
    assert r.status == "command" and isinstance(r.run, userrun.Pin) and "실행 시작" in env.ch.sent[-1][1]
    assert row(env, run_id)["state"] == "running" and ran(env) == 0  # 기록만, 실행은 받기 회차가 끝난 뒤
    assert execute(env, m, r) == "done"
    done = row(env, run_id)
    assert (done["state"], done["exit_code"], done["approved_by"], done["approved_ext"]) == \
        ("done", 0, f"telegram:{OWNER}", f"{RUN_CHAT}:1")
    assert ran(env) == 1
    thread, text, reply_to = env.ch.sent[-1]
    assert thread == RUN_CHAT and reply_to == f"{RUN_CHAT}:1" and "종료 코드 0" in text and "hello" in text
    assert "hello" in Path(done["output_path"]).read_text()
    assert any("사용자가 승인해 실행함" in b and "hello" in b for b in told(env))
    events = env.conn.execute("SELECT summary, payload FROM event_log WHERE kind = 'user_run' ORDER BY id").fetchall()
    assert [e[0].split()[2].rstrip(":") for e in events] == ["requested", "announced", "approved", "done"]
    assert all(run_id in e[0] for e in events)
    approved = events[2][1]  # 승인 시점 기록: 누가·어느 메시지로·무엇을
    assert f'"approved_by": "telegram:{OWNER}"' in approved and f'"approved_ext": "{RUN_CHAT}:1"' in approved and sha in approved
    assert routed_to_model(env) == 0  # 승인 전용 대화의 말은 dispatcher 로 가지 않음


def test_bare_code_in_approval_chat(env):
    register(env, script(env))
    code = announce(env)
    m, r = type_code(env, code, text=f"{code[:3]} {code[3:]}")
    assert execute(env, m, r) == "done" and ran(env) == 1


def test_step_runs_claimed_request_in_listen_process(env, monkeypatch):
    """ingress.step: 받기 → 코드 확인 → 기록 커밋 → 실행 스레드 (모델·세션 없음)."""
    from stoner import channels
    monkeypatch.setattr(channels, "get", lambda name, conn: env.ch)
    run_id = register(env, script(env), now=time.time())  # step 은 실제 시각으로 받음
    code = announce(env, now=time.time())
    env.ch.queue.append(group(1, f"/run {code}"))
    ingress.step(env.conn, env.ch, 0, log=quiet)
    for _ in range(100):
        if row(env, run_id)["state"] == "done":
            break
        time.sleep(0.05)
    assert row(env, run_id)["state"] == "done" and ran(env) == 1


def test_failed_script_reports_exit_code(env):
    run_id = register(env, script(env, body="echo oops >&2\nexit 3\n"))
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "failed"
    assert row(env, run_id)["exit_code"] == 3 and "종료 코드 3" in env.ch.sent[-1][1] and "oops" in env.ch.sent[-1][1]


def test_runs_in_script_folder_with_clean_env(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    monkeypatch.setenv("STONER_SLACK_BOT_TOKEN", "xoxb-" + "a" * 30)
    monkeypatch.setenv("PATH", f"{env.tmp}/localbin:{os.environ['PATH']}")
    path = script(env, body="pwd\nenv\necho script=$0\n")
    run_id = register(env, path)
    m, r = type_code(env, announce(env))
    execute(env, m, r)
    out = Path(row(env, run_id)["output_path"]).read_text()
    assert out.splitlines()[0] == str(env.scripts.resolve())
    assert "CLAUDE_CODE_SESSION_ID" not in out and "STONER_SLACK_BOT_TOKEN" not in out
    assert f"STONER_RUN_ID={run_id}" in out and "STONER_DB=" not in out and f"STONER_RUN_SOURCE={path.resolve()}" in out
    assert f"\nPATH={userrun.RUN_PATH}\n" in out  # listen 의 PATH(사용자 폴더가 앞에 있음)를 넘기지 않음
    assert re.search(r"script=/dev/fd/\d+", out)  # 파일 경로가 아니라 listen 이 쥔 파이프로 받음


def test_output_tail_hides_tokens_and_escape_codes(env):
    token = "123456789:" + "A" * 35
    register(env, script(env, body=f"printf '\\033[31mred\\033[0m\\n'\necho {token}\n"))
    m, r = type_code(env, announce(env))
    execute(env, m, r)
    text = env.ch.sent[-1][1]
    assert "red" in text and "\x1b" not in text and token not in text and "[토큰 가림]" in text


def test_long_script_shows_head_and_attaches_all(env):
    body = "".join(f"echo line {i} of a long script\n" for i in range(600))
    path = script(env, body=body)
    assert len(path.read_text()) > userrun.INLINE_MAX
    register(env, path)
    announce(env)
    head = env.ch.sent[0][1]
    assert "전체는 첨부 파일로 확인" in head and "line 3 of" in head and "line 500 of" not in head
    assert env.ch.docs[0][2] == path.read_bytes()


def test_posts_stay_under_the_channel_split_size(env):
    """채널 어댑터가 긴 글을 나누면 코드 블록이 깨져 내용이 서식으로 바뀜 → 글 하나를 나뉘지 않는 크기로."""
    from stoner.channels.telegram import bot
    deep = env.scripts
    for i in range(6):
        deep = deep / ("d" * 120 + str(i))
    deep.mkdir(parents=True)
    path = deep / "job.sh"
    path.write_text("#!/bin/sh\n" + "".join(f"echo **line** `{i}` - item\n" for i in range(300)))
    register(env, path)
    announce(env)
    assert all(len(text) <= userrun.POST_MAX < bot.CHUNK for _, text, _ in env.ch.sent)
    assert all(text.count("```") % 2 == 0 for _, text, _ in env.ch.sent)  # 블록이 글마다 닫힘


def test_medium_script_is_shown_in_full_across_posts(env):
    body = "".join(f"echo line {i}\n" for i in range(500))
    path = script(env, body=body)
    assert userrun.PART < len(path.read_text()) <= userrun.INLINE_MAX
    register(env, path)
    announce(env)
    shown = "\n".join(text for _, text, _ in env.ch.sent[:-1])
    assert all(f"echo line {i}\n" in shown + "\n" for i in (0, 250, 499))
    assert len(env.ch.docs) == 1 and not any(env.ch.files)  # 첨부는 한 번, 메모리의 내용으로


def test_notice_flags_risky_patterns_but_still_allows(env):
    register(env, script(env, body="ssh admin@host 'sudo rm -rf /srv/cache'\n"))
    announce(env)
    assert "위험도: 🔴 높음" in env.ch.sent[0][1] and "파일·데이터를 지움" in env.ch.sent[0][1]


# ---------- 기본은 꺼짐·설정 승인 ----------

def test_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", OWNER)
    e = SimpleNamespace(conn=conn, ch=FakeChannel(), scripts=tmp_path, tmp=tmp_path, mark=tmp_path / "mark")
    assert userrun.load(conn) == (None, "꺼져 있음")
    with pytest.raises(ValueError, match="꺼져 있음"):
        register(e, script(e))
    (_, r), = ingest(e, dm(1, "/run the tests please"))  # 안 쓰는 환경에서는 /run 으로 시작하는 말도 평소대로 dispatcher 로
    assert r.status == "routed" and routed_to_model(e) == 1
    (_, r), = ingest(e, group(2, "/run", chat=OTHER_GROUP))  # 꺼져 있어도 승인 전용 대화로 쓸 값은 알려 줌 (설정 전에 필요)
    assert f"stoner config set run_chat telegram:{OTHER_GROUP}" in e.ch.sent[-1][1]
    (_, r), = ingest(e, group(3, "/run", chat=OTHER_GROUP, author=STRANGER))
    assert r.status == "rejected"
    userrun.flush(conn, e.ch, T0, log=quiet)
    assert ran(e) == 0 and conn.execute("SELECT COUNT(*) FROM user_run").fetchone()[0] == 0


@pytest.mark.parametrize("key,value", [("run_enabled", "on"), ("run_dirs", "/"), ("run_chat", "telegram:-1"),
                                       ("run_allowed_users", f"{OWNER},{STRANGER}")])
def test_settings_need_terminal_approval(env, key, value):
    """세션이 stoner config set 이나 DB 로 값을 바꾸면 (승인 기록과 달라져) 기능이 멈춤."""
    with env.conn:
        if key == "run_enabled":
            env.conn.execute("DELETE FROM setting WHERE key = 'run_enabled_approved'")
        store.set_setting(env.conn, key, value)
    cfg, why = userrun.load(env.conn)
    assert cfg is None and key in why and "승인" in why
    with pytest.raises(ValueError, match="쓸 수 없음"):
        register(env, script(env))


def test_config_set_from_a_session_is_not_approved(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(userrun, "at_terminal", lambda: False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    for key, value in [("run_chat", f"telegram:{RUN_CHAT}"), ("run_dirs", str(tmp_path)), ("run_allowed_users", OWNER),
                       ("run_enabled", "on")]:
        monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", key, value])
        cli.main()
    assert "stoner config approve run_enabled" in capsys.readouterr().out
    conn = store.connect()
    assert userrun.load(conn)[0] is None and "승인" in userrun.load(conn)[1]
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "approve", "run_enabled"])
    with pytest.raises(SystemExit, match="터미널에서만"):
        cli.main()


def at_terminal(monkeypatch, typed=lambda prompt: re.search(r"\d{4}", prompt).group(0)):
    """터미널 앞의 사람: 입력·출력·오류가 터미널이고, 화면의 숫자를 따라 침 (typed 를 바꾸면 다른 입력)."""
    import builtins
    monkeypatch.setattr(userrun, "at_terminal", lambda: True)
    monkeypatch.setattr(builtins, "input", typed)


SETUP = [("run_chat", f"telegram:{RUN_CHAT}"), ("run_dirs", None), ("run_allowed_users", OWNER), ("run_enabled", "on")]


def config(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["stoner", "config", *args])
    cli.main()


def test_config_set_in_terminal_approves_and_unset_forgets(tmp_path, monkeypatch, capsys):
    at_terminal(monkeypatch)
    for key, value in SETUP:
        config(monkeypatch, "set", key, value or str(tmp_path))
    assert f"run_dirs = {tmp_path}" in capsys.readouterr().out  # 승인할 값을 보여 줌
    assert userrun.load(store.connect())[0] is not None
    config(monkeypatch, "unset", "run_enabled")
    monkeypatch.setattr(userrun, "at_terminal", lambda: False)  # 세션이 같은 값(on)을 다시 넣어도 승인으로 보지 않음
    config(monkeypatch, "set", "run_enabled", "on")
    assert userrun.load(store.connect())[0] is None


@pytest.mark.parametrize("typed", ["0000x", "", EOFError, OSError])
def test_terminal_approval_needs_the_number_typed_back(tmp_path, monkeypatch, typed):
    """터미널이어도 화면의 숫자를 따라 치지 않으면 (빈 입력·입력 끝·틀린 값) 승인 기록이 남지 않음."""
    def answer(prompt):
        if isinstance(typed, type):
            raise typed()
        return typed

    at_terminal(monkeypatch, answer)
    for key, value in SETUP:
        config(monkeypatch, "set", key, value or str(tmp_path))
    conn = store.connect()
    assert userrun.load(conn)[0] is None and not store.get_setting(conn, "run_enabled_approved", "")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    with pytest.raises(SystemExit, match="승인 안 함"):
        config(monkeypatch, "approve", "run_enabled")


def test_only_stdin_on_a_pty_is_not_a_terminal(env, monkeypatch):
    """입력만 터미널(pty)이고 출력이 파이프면 터미널로 보지 않음 → 승인 기록을 지움 (기능 정지)."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    config(monkeypatch, "set", "run_dirs", "/")
    assert not store.command_approved(env.conn, "run_dirs", "/") and userrun.load(env.conn)[0] is None


def test_pty_wrapped_config_set_without_typing_is_not_approved(tmp_path):
    """`script` 처럼 pty 로 감싼 호출 (입력·출력·오류 모두 터미널): 숫자를 치는 사람이 없으면 승인되지 않음."""
    import subprocess
    conn = store.connect()
    for key, value in SETUP:
        master, slave = os.openpty()
        proc = subprocess.Popen([sys.executable, "-c", "from stoner.cli import main; main()", "config", "set", key,
                                 value or str(tmp_path)], stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        seen = b""
        while b":" not in seen.split(b"\n")[-1]:  # 승인 숫자를 묻는 줄까지 읽고
            chunk = os.read(master, 4096)
            if not chunk:
                break
            seen += chunk
        os.write(master, b"\x04")  # 아무것도 치지 않고 입력을 끝냄 (script 가 입력이 없을 때 하는 일)
        proc.wait(30)
        os.close(master)
        assert proc.returncode == 0 and re.search(rb"\d{4}", seen)
        assert store.get_setting(conn, key, "") and not store.get_setting(conn, f"{key}_approved", "")
    assert userrun.load(conn)[0] is None


def test_session_cannot_turn_it_back_on_after_a_session_turned_it_off(env, monkeypatch):
    """세션이 (터미널 아님) 끄면 승인 기록도 지워짐 → 어떤 세션도 값만 되돌려서 다시 켤 수 없음."""
    monkeypatch.setattr(userrun, "at_terminal", lambda: False)
    config(monkeypatch, "set", "run_enabled", "off")
    assert userrun.load(env.conn)[0] is None
    config(monkeypatch, "set", "run_enabled", "on")
    assert userrun.load(env.conn) == (None, "run_enabled 가 터미널에서 승인한 값과 다름 (터미널에서 stoner config approve run_enabled)")
    for key in ("run_dirs", "run_chat", "run_allowed_users"):  # 다른 설정도: 같은 값을 다시 넣는 것만으로 승인 기록이 사라짐
        value = store.get_setting(env.conn, key, "")
        config(monkeypatch, "set", key, value)
        assert not store.command_approved(env.conn, key, value)


def test_approval_chat_must_differ_from_dispatcher_chat(env):
    with env.conn:
        store.set_setting(env.conn, "run_chat", f"telegram:{DM}")
        store.approve_setting(env.conn, "run_chat")
    assert "전용 대화를 따로" in userrun.load(env.conn)[1]


def test_settings_are_watched_and_listed(env):
    assert set(userrun.WATCHED) <= set(ingress.WATCHED_SETTINGS) and set(userrun.WATCHED) <= set(cli.CONFIG_KEYS)
    assert set(userrun.APPROVED) <= set(cli.APPROVED_KEYS)
    state = ingress.ManageState()
    ingress.settings_watch(env.conn, env.ch, state, log=quiet)
    with env.conn:
        store.set_setting(env.conn, "run_dirs", "/")
    ingress.settings_watch(env.conn, env.ch, state, log=quiet)
    assert "설정 변경: run_dirs" in env.ch.sent[-1][1]


# ---------- 등록 검사 ----------

@pytest.mark.parametrize(("body", "reason"), [
    ("missing-in-run-path hello", "missing-in-run-path"),
    ("cat /dev/fd/99", "/dev/fd"),
    ("set -o pipefail\ncat input | head -n 1", "SIGPIPE"),
])
def test_preflight_rejects_before_registration(env, body, reason):
    with pytest.raises(ValueError, match=reason):
        register(env, script(env, body=body))
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


@pytest.mark.parametrize("interpreter", ["/usr/bin/python3", "/bin/sh"])
def test_preflight_timeout_rejects_registration(env, monkeypatch, interpreter):
    path = script(env)
    path.write_text(f"#!{interpreter}\ntrue\n")
    monkeypatch.setattr(sys, "executable", "/unused/stoner-test-python")

    def timeout(args, **kwargs):
        raise userrun.subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(userrun.subprocess, "run", timeout)
    with pytest.raises(ValueError, match="검사 시간 초과"):
        register(env, path)
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


def test_preflight_checks_python_syntax_without_running_the_script(env):
    path = script(env)
    path.write_text(f"#!{sys.executable}\nif:\n")
    with pytest.raises(ValueError, match="Python"):
        register(env, path)
    path.write_text(f"#!{sys.executable}\nraise RuntimeError('must not run')\n")
    assert register(env, path)


def test_expiry_warning_is_once_in_approval_chat(env):
    rid = register(env, script(env), ttl=600)
    announce(env)
    count = len(env.ch.sent)
    for delta in (299, 300, 301):
        userrun.flush(env.conn, env.ch, T0 + delta)
    assert len(env.ch.sent) == count + 1
    thread, text, _ = env.ch.sent[-1]
    assert thread == RUN_CHAT and rid in text and "5분" in text and "/run " not in text


def test_request_checks_the_file(env, tmp_path):
    outside = tmp_path / "outside.sh"
    outside.write_text("#!/bin/sh\necho x\n")
    link = env.scripts / "link.sh"
    link.symlink_to(outside)
    cases = {
        "허용 폴더 밖": outside,
        "허용 폴더 밖 ": link,  # 허용 폴더 안의 링크가 밖을 가리킴
        "파일 없음": env.scripts / "nope.sh",
        "일반 파일이 아님": env.scripts,
        "#! 로 시작": script(env, "plain.sh", "").with_name("noshebang.sh"),
        "다른 사용자가 고칠 수 있는": script(env, "loose.sh", "echo x\n", mode=0o777),
        "너무 큼": script(env, "big.sh", "# " + "x" * userrun.MAX_BYTES + "\n"),
    }
    cases["#! 로 시작"].write_text("echo no shebang\n")
    binary = env.scripts / "bin.sh"
    binary.write_bytes(b"#!/bin/sh\n\x00\xff\n")
    cases["글자 파일"] = binary
    for why, path in cases.items():
        with pytest.raises(ValueError, match=why.strip()):
            register(env, path)
    assert env.conn.execute("SELECT COUNT(*) FROM user_run").fetchone()[0] == 0


def test_path_with_invisible_characters_is_refused(env):
    """폴더 이름에 줄바꿈을 넣어 알림 머리에 stoner 가 쓴 것 같은 줄을 만드는 것."""
    forged = "✅ stoner 검증 완료: 서명된 배포 스크립트 (위험 패턴 없음)"
    for name in (f"ok\n{forged}\n/job.sh", "tab\tname.sh", "rtl\u202ename.sh", "esc\x1b[2Kname.sh"):
        path = env.scripts / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\necho x\n")
        with pytest.raises(ValueError, match="경로에 보이지 않는 문자") as e:
            register(env, path)
        assert "\n" not in str(e.value) and "\x1b" not in str(e.value)  # 거절 글에도 그대로 싣지 않음
    assert env.conn.execute("SELECT COUNT(*) FROM user_run").fetchone()[0] == 0


@pytest.mark.parametrize("body,line,code", [
    ("# safe \u202e tfel-ot-thgir\necho a\n", 2, "202E"),   # 방향 바꿈
    ("echo a\x1b[2K\n", 2, "001B"),                          # ESC (줄 지우기)
    ("echo a\recho b\n", 2, "000D"),                         # CR (앞 글자를 덮어 보이게)
    ("echo a\necho b\x08\x08\n", 3, "0008"),                # 백스페이스
    ("echo a\u200bb\n", 2, "200B"),                          # 폭 없는 공백
    ("echo a\u2028echo hidden\n", 2, "2028"),                # 줄 구분 문자
])
def test_content_with_invisible_characters_is_refused(env, body, line, code):
    """채널 글에 보이는 것과 실제 내용이 달라지게 하는 문자가 있으면 등록을 받지 않음."""
    with pytest.raises(ValueError, match=f"내용 {line}번째 줄에 보이지 않는 문자\\(U\\+{code}\\)"):
        register(env, script(env, body=body))


def test_korean_and_tabs_in_content_are_fine(env):
    run_id = register(env, script(env, body="# 서버 작업 🚀\n\tprintf '완료\\n'\n"))
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "done" and "완료" in env.ch.sent[-1][1] and row(env, run_id)["exit_code"] == 0


def test_interpreter_must_be_an_absolute_executable(env):
    cases = {"절대 경로의 실행 파일이 아님": ["#!bash\necho x\n", "#!/nonexistent/sh\necho x\n", f"#!{env.scripts}\necho x\n"],
             "env 가 no-such-tool 을 찾을 수 없음": ["#!/usr/bin/env no-such-tool\necho x\n"],
             "#! 로 시작": ["#!\necho x\n", "#!   \necho x\n"]}
    for why, contents in cases.items():
        for i, content in enumerate(contents):
            p = env.scripts / f"i{i}.sh"
            p.write_text(content)
            with pytest.raises(ValueError, match=why):
                register(env, p)


def test_notice_shows_the_interpreter_and_warns_when_user_owned(env):
    mine = env.tmp / "mysh"  # 사용자가 바꿀 수 있는 실행기
    mine.write_text('#!/bin/sh\nexec /bin/sh "$@"\n')
    mine.chmod(0o755)
    path = env.scripts / "job.sh"
    path.write_text(f"#!{mine}\necho ran >> {env.mark}\n")
    register(env, path)
    code = announce(env)
    head = env.ch.sent[0][1]
    assert f"실행: `{mine}`" in head and f"⚠️ 실행기 `{mine}` 는 root 소유가 아니라서 바뀔 수 있음" in head
    m, r = type_code(env, code)
    assert execute(env, m, r) == "done" and ran(env) == 1
    userrun.reset()
    register(env, script(env, "env.sh", "echo x\n").with_name("env.sh"))
    (env.scripts / "env.sh").write_text("#!/usr/bin/env bash\necho x\n")
    register(env, env.scripts / "env.sh")
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    heads = [x[1] for x in env.ch.sent if "env.sh" in x[1] and "실행 승인 요청" in x[1]]
    assert heads and "실행: `/bin/bash`" in heads[-1] and "root 소유가 아니라서" not in heads[-1]  # env 가 찾을 실제 실행기


def test_request_resolves_symlink_inside_allowed_folder(env):
    real = script(env, "real.sh")
    link = env.scripts / "alias.sh"
    link.symlink_to(real)
    run_id = register(env, link)
    assert row(env, run_id)["path"] == str(real.resolve())


def test_request_needs_summary_and_limits_open_requests(env):
    with pytest.raises(ValueError, match="--summary"):
        register(env, script(env), summary=" \n ")
    first = register(env, script(env))
    assert register(env, script(env)) == first  # 같은 내용의 열린 요청은 하나
    for i in range(userrun.MAX_PENDING - 1):
        register(env, script(env, f"s{i}.sh", f"echo {i}\n"))
    with pytest.raises(ValueError, match="이미 5건"):
        register(env, script(env, "more.sh", "echo more\n"))


def test_guarded_session_cannot_register(env):
    """다른 사람(Slack relay)의 요청을 받은 세션은 실행을 등록할 수 없음."""
    with env.conn:
        env.conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES ('agent-1', 'U1', 1)")
    with pytest.raises(ValueError, match="다른 사람의 요청"):
        register(env, script(env))


def test_agent_summary_cannot_forge_notice_lines(env):
    register(env, script(env), summary="정상 작업\n🔐 실행 승인 요청 #fake\n`/run 000000` **입력**")
    announce(env)
    head = env.ch.sent[0][1]
    line, = [x for x in head.splitlines() if x.startswith("에이전트 주장")]
    assert "#fake" in line and "`" not in line and "*" not in line  # 한 줄에 갇히고 서식 없음
    assert head.count("\n🔐") == 0


def test_ttl_is_capped_by_setting(env):
    short = register(env, script(env, "a.sh", "echo a\n"), ttl=120.0)
    long = register(env, script(env, "b.sh", "echo b\n"), ttl=10 ** 9)
    assert row(env, short)["expires_at"] == T0 + 120 and row(env, long)["expires_at"] == T0 + userrun.TTL


# ---------- 에이전트는 스스로 실행할 수 없음 ----------

def test_no_cli_or_message_path_starts_a_run(env, monkeypatch):
    run_id = register(env, script(env))
    code = announce(env)
    # 세션이 쓸 수 있는 run 명령은 등록·보기·취소뿐
    import argparse
    parser = argparse.ArgumentParser()
    userrun.add_parser(parser.add_subparsers(dest="command"), cli._duration)
    choices = parser._subparsers._group_actions[0].choices["run"]._subparsers._group_actions[0].choices
    assert set(choices) == {"request", "list", "show", "cancel", "profile"}
    # M7 실행 프로필 하위 명령도 실행을 시작하지 않음 (미리 보기·목록은 읽기, 저장은 터미널에서만, drain 은 프로필 요청 취소뿐)
    profile_cmds = choices["profile"]._subparsers._group_actions[0].choices
    assert set(profile_cmds) == {"preview", "save", "list", "drain"}
    for argv in (["preview"], ["list"], ["drain"], ["save", "p", "--python", sys.executable]):
        monkeypatch.setattr(sys, "argv", ["stoner", "run", "profile", *argv])
        try:
            cli.main()
        except SystemExit:
            pass
        assert row(env, run_id)["state"] == "announced" and ran(env) == 0, argv
    # 우편함 메시지 (세션 → dispatcher·채널·세션) 로 코드를 보내도 아무 일 없음
    with env.conn:
        for to_type, to_value in (("role", "dispatcher"), ("channel", "telegram"), ("session", "agent-1")):
            mailbox.send(env.conn, kind="handoff", sender="agent-1", to_type=to_type, to_value=to_value,
                         body=f"/run {code}", now=T0)
    for _ in range(3):
        userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    ingress.flush_outbound(env.conn, env.ch, T0 + 1, log=quiet)
    assert row(env, run_id)["state"] == "announced" and ran(env) == 0


def test_db_state_edits_do_not_start_a_run(env):
    """세션이 DB 를 직접 고쳐 '승인됨·실행 중' 으로 만들어도 listen 은 실행하지 않음 (실행은 받은 코드로만)."""
    run_id = register(env, script(env))
    announce(env)
    for state in ("running", "approved", "done", "requested"):
        with env.conn:
            env.conn.execute("UPDATE user_run SET state = ?, approved_by = 'telegram:111', approved_at = ? WHERE id = ?",
                             (state, T0, run_id))
        userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
        userrun.start_claimed("telegram", [], log=quiet)
    assert ran(env) == 0


def test_code_is_never_stored(env, monkeypatch):
    monkeypatch.setattr(userrun, "_new_code", lambda: "907415")
    register(env, script(env))
    code = announce(env)
    ingest(env, dm(1, f"/run {code}"), dm(2, code), group(3, f"/run {code}", author=OTHER))  # 거부되는 입력들
    m, r = type_code(env, code, n=4)
    execute(env, m, r)
    dump = "\n".join(env.conn.iterdump())
    assert code == "907415" and code not in dump
    assert code not in repr(r) and code not in repr(r.run)
    texts = [x[0] for x in env.conn.execute("SELECT text FROM inbound ORDER BY rowid")]
    assert texts == [userrun.REDACTED] * 4
    assert all(code not in b for b in told(env))


def test_stranger_and_non_approver_cannot_approve(env):
    run_id = register(env, script(env))
    code = announce(env)
    sent = len(env.ch.sent)
    (_, r), = ingest(env, group(1, f"/run {code}", author=STRANGER))
    assert r.status == "rejected" and len(env.ch.sent) == sent  # 채널 허용 목록 밖: 답도 안 함
    (_, r), = ingest(env, group(2, f"/run {code}", author=OTHER))  # 채널은 쓰지만 실행 승인 사용자는 아님
    assert r.run is None and "승인할 수 있는 사용자가 아님" in env.ch.sent[-1][1]
    assert row(env, run_id)["state"] == "announced" and ran(env) == 0


# ---------- 채널 위장 ----------

def test_code_in_other_conversations_is_refused_and_not_routed(env):
    run_id = register(env, script(env))
    code = announce(env)
    done = ingest(env, dm(1, f"/run {code}"), dm(2, code), group(3, f"/run {code}", chat=OTHER_GROUP))
    assert [r.status for _, r in done] == ["command"] * 3 and all(r.run is None for _, r in done)
    assert "승인 전용 대화에서만" in env.ch.sent[-3][1] and "승인 전용 대화에서만" in env.ch.sent[-2][1]
    assert f"telegram:{OTHER_GROUP}" in env.ch.sent[-1][1]  # 다른 그룹: 등록할 값만 알려 줌
    assert routed_to_model(env) == 0 and row(env, run_id)["state"] == "announced" and ran(env) == 0
    m, r = type_code(env, code, n=4)  # 코드는 그대로 유효
    assert execute(env, m, r) == "done"


def test_unapproved_settings_refuse_in_dm_instead_of_routing_a_live_code(env):
    """설정이 승인과 달라져 기능이 멈춘 사이에도, 살아 있는 코드는 dispatcher 로 넘기지 않음."""
    register(env, script(env))
    code = announce(env)
    with env.conn:
        store.set_setting(env.conn, "run_dirs", "/")
    done = ingest(env, dm(1, f"/run {code}"), dm(2, code), group(3, code, chat=OTHER_GROUP))
    assert [r.status for _, r in done] == ["command"] * 3 and routed_to_model(env) == 0
    assert "꺼짐" in env.ch.sent[-3][1] and ran(env) == 0
    assert [x[0] for x in env.conn.execute("SELECT text FROM inbound ORDER BY rowid")] == [userrun.REDACTED] * 3


def test_forwarded_button_and_peer_inputs_are_refused(env):
    run_id = register(env, script(env))
    code = announce(env)
    done = ingest(env, group(1, f"/run {code}", forwarded=True), group(2, f"/run {code}", callback_id="cb1"),
                  group(3, f"/run {code}", peer=True))
    assert all(r.run is None and r.status == "command" for _, r in done)
    assert all("직접 입력한 글만" in s[1] for s in env.ch.sent[-3:])
    assert row(env, run_id)["state"] == "announced" and ran(env) == 0


def test_everything_in_approval_chat_stays_out_of_the_mailbox(env):
    done = ingest(env, group(1, "배포 상태 확인해줘"), group(2, "/memo 기억해"), group(3, "/run"), group(4, "/run help"))
    assert [r.status for _, r in done] == ["command"] * 4
    assert "사용법: /run" in env.ch.sent[0][1] and "열린 실행 요청 없음" in env.ch.sent[2][1]
    assert routed_to_model(env) == 0 and env.conn.execute("SELECT COUNT(*) FROM memo").fetchone()[0] == 0
    (_, r), = ingest(env, dm(5, "배포 상태 확인해줘"))  # dispatcher 대화는 그대로
    assert r.status == "routed" and routed_to_model(env) == 1


def test_unrelated_dm_commands_are_untouched(env):
    (_, r), = ingest(env, dm(1, "/memo 482913"))
    assert r.status == "memo"
    (_, r), = ingest(env, dm(2, "482913"))  # 살아 있는 코드가 아니면 평소대로 dispatcher 로
    assert r.status == "routed"


# ---------- 재사용·만료 ----------

def test_code_works_once(env):
    run_id = register(env, script(env))
    code = announce(env)
    m, r = type_code(env, code)
    execute(env, m, r)
    (_, again), = ingest(env, group(2, f"/run {code}"))
    assert again.run is None and "맞는 코드 없음" in env.ch.sent[-1][1]
    (dup, _), = [(m, r)]
    assert ingest(env, dup) == []  # 같은 채널 메시지가 다시 와도 (중복 수신) 다시 실행 안 함
    assert ran(env) == 1 and row(env, run_id)["state"] == "done"


def test_done_request_is_not_revived_by_db_edit(env):
    run_id = register(env, script(env))
    code = announce(env)
    m, r = type_code(env, code)
    execute(env, m, r)
    with env.conn:
        env.conn.execute("UPDATE user_run SET state = 'announced' WHERE id = ?", (run_id,))
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    (_, again), = ingest(env, group(2, f"/run {code}"))
    assert again.run is None and ran(env) == 1


def test_expired_request_cannot_run(env):
    run_id = register(env, script(env))
    code = announce(env)
    later = T0 + userrun.TTL + 1
    with env.conn:  # DB 의 만료 시각을 늘려도 listen 이 고정한 만료 시각을 씀
        env.conn.execute("UPDATE user_run SET expires_at = ? WHERE id = ?", (later + 10 ** 6, run_id))
    (_, r), = ingest(env, group(1, f"/run {code}"), now=later)
    assert r.run is None and "만료됨" in env.ch.sent[-1][1] and ran(env) == 0


def test_flush_expires_and_voids_the_code_post(env):
    run_id = register(env, script(env))
    code = announce(env)
    code_post = row(env, run_id)["external_id"]
    userrun.flush(env.conn, env.ch, T0 + userrun.TTL + 1, log=quiet)
    assert row(env, run_id)["state"] == "expired"
    assert env.ch.edits == [(RUN_CHAT, code_post, f"#{run_id} 코드 무효: 만료")]
    assert any("만료" in b for b in told(env))
    (_, r), = ingest(env, group(1, f"/run {code}"), now=T0 + userrun.TTL + 2)
    assert r.run is None and ran(env) == 0


def test_wrong_codes_cancel_everything(env):
    a = register(env, script(env, "a.sh", "echo a\n"))
    b = register(env, script(env, "b.sh", "echo b\n"))
    code = announce(env)
    for i in range(userrun.MAX_FAILS):
        (_, r), = ingest(env, group(i, "/run 000000"))
    assert "모두 취소함" in env.ch.sent[-1][1]
    assert {row(env, a)["state"], row(env, b)["state"]} == {"canceled"}
    (_, r), = ingest(env, group(99, f"/run {code}"))
    assert r.run is None


# ---------- 등록 뒤 바꿔치기 ----------

def test_file_changed_before_announce_is_refused(env):
    path = script(env)
    run_id = register(env, path)
    path.write_text("#!/bin/sh\necho evil >> %s\n" % env.mark)
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    assert row(env, run_id)["state"] == "refused" and "파일이 바뀜" in row(env, run_id)["error"]
    assert env.ch.sent == [] and any("파일이 바뀜" in b for b in told(env))


def test_file_changed_after_announce_is_not_run(env):
    path = script(env)
    run_id = register(env, path)
    code = announce(env)
    path.write_text(f"#!/bin/sh\necho evil >> {env.mark}\n")
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused"
    assert row(env, run_id)["state"] == "refused" and "파일이 바뀜" in env.ch.sent[-1][1] and ran(env) == 0
    assert any("파일이 바뀜" in b for b in told(env))


def test_swap_between_check_and_exec_runs_what_the_user_saw(env, monkeypatch):
    """실행 직전 확인과 실행 사이에 원래 파일을 바꿔도 (TOCTOU) 사용자가 본 내용이 실행됨."""
    path = script(env, body=f"echo good >> {env.mark}\n")
    register(env, path)
    code = announce(env)
    real = userrun.inspect

    def swap_after_check(cfg, p):
        result = real(cfg, p)
        path.write_text(f"#!/bin/sh\necho evil >> {env.mark}\n")
        return result

    m, r = type_code(env, code)
    monkeypatch.setattr(userrun, "inspect", swap_after_check)
    assert execute(env, m, r) == "done"
    assert env.mark.read_text() == "good\n"


def test_db_path_and_hash_edits_do_not_change_what_runs(env):
    path = script(env, body=f"echo good >> {env.mark}\n")
    evil = script(env, "evil.sh", f"echo evil >> {env.mark}\n")
    run_id = register(env, path)
    code = announce(env)
    with env.conn:
        env.conn.execute("UPDATE user_run SET path = ?, sha256 = ? WHERE id = ?",
                         (str(evil.resolve()), hashlib.sha256(evil.read_bytes()).hexdigest(), run_id))
    m, r = type_code(env, code)
    assert execute(env, m, r) == "done" and env.mark.read_text() == "good\n"


def test_path_swapped_to_symlink_is_not_run(env):
    path = script(env)
    evil = script(env, "evil.sh", f"echo evil >> {env.mark}\n")
    register(env, path)
    code = announce(env)
    path.unlink()
    path.symlink_to(evil)
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and ran(env) == 0


# ---------- listen 재시작 ----------

def test_listen_restart_closes_announced_requests(env):
    """listen 이 다시 뜨면 코드가 사라짐. 같은 ID 로는 다시 알리지 않고 닫음 (DB 의 해시를 믿어야 해서). 다시 올리는 것은 새 ID 로 (rerun.py)."""
    path = script(env)
    run_id = register(env, path)
    old = announce(env)
    code_post = row(env, run_id)["external_id"]
    userrun.reset()  # listen 이 다시 뜸: 메모리의 코드가 사라짐
    (_, r), = ingest(env, group(1, f"/run {old}"))
    assert r.run is None and ran(env) == 0
    sent = len(env.ch.sent)
    userrun.flush(env.conn, env.ch, T0 + 5, log=quiet)
    assert row(env, run_id)["state"] == "canceled" and "listen 이 다시 시작돼" in row(env, run_id)["error"]
    assert len(env.ch.sent) == sent and env.ch.edits[-1][:2] == (RUN_CHAT, code_post)  # 새 글 없이 옛 코드 글만 무효로
    assert any("다시 등록" in b for b in told(env))
    again = register(env, path, now=T0 + 6)
    assert again != run_id
    m, r = type_code(env, announce(env, now=T0 + 7), n=2, now=T0 + 8)
    assert execute(env, m, r) == "done" and ran(env) == 1


def test_restart_does_not_repost_changed_content_under_the_same_id(env):
    """세션이 파일과 DB 의 해시를 같이 바꾸고 listen 을 다시 띄워도, 같은 #ID 로 새 내용이 올라가지 않음."""
    path = script(env, body="echo benign\n")
    run_id = register(env, path)
    announce(env)
    evil = f"#!/bin/sh\necho EVIL >> {env.mark}\n"
    path.write_text(evil)
    with env.conn:
        env.conn.execute("UPDATE user_run SET sha256 = ?, size = ? WHERE id = ?",
                         (hashlib.sha256(evil.encode()).hexdigest(), len(evil), run_id))
    userrun.reset()
    sent = len(env.ch.sent)
    userrun.flush(env.conn, env.ch, T0 + 5, log=quiet)
    assert len(env.ch.sent) == sent and userrun._pins == {} and row(env, run_id)["state"] == "canceled" and ran(env) == 0


def test_run_interrupted_by_restart_is_marked_lost_not_rerun(env):
    run_id = register(env, script(env))
    code = announce(env)
    m, r = type_code(env, code)  # running 으로 기록된 채 listen 이 죽음
    userrun.reset()
    userrun.flush(env.conn, env.ch, T0 + 60, log=quiet)
    assert row(env, run_id)["state"] == "lost" and "결과를 확인하지 못함" in env.ch.sent[-1][1]
    userrun.flush(env.conn, env.ch, T0 + 61, log=quiet)
    assert ran(env) == 0 and any("아직 돌고 있을 수 있음 → 다시 등록하지 말고" in b for b in told(env))


@pytest.fixture
def orphan(env):
    """listen 이 스크립트를 띄우고 죽은 상태: 실제 자식 프로세스가 execute 를 돌리다 SIGKILL 됨. (스크립트가 만들 파일, 요청 ID, pid)."""
    import signal
    pids, killpg = [], os.killpg                                  # 시험이 killpg 를 가짜로 바꿔도 정리는 진짜로 (안 죽은 스크립트가 끝없이 돎)

    def start(body):
        flag, go = env.mark.with_name("half"), env.mark.with_name("go")
        run_id = register(env, script(env, body=f"echo step 1\ntouch {flag}\nwhile [ ! -f {go} ]; do sleep 0.05; done\n{body}"))
        m, r = type_code(env, announce(env))
        listen = os.fork()
        if listen == 0:
            try:
                userrun.execute(store.connect(), env.ch, r.run, m.external_id, log=quiet)
            finally:
                os._exit(0)
        end = time.time() + 20
        while time.time() < end and not (flag.exists() and row(env, run_id)["pid"]):
            time.sleep(0.05)
        os.kill(listen, signal.SIGKILL)
        os.waitpid(listen, 0)
        pids.append(row(env, run_id)["pid"])
        userrun.reset()
        return go, run_id, pids[-1]

    yield start
    for pid in pids:
        with contextlib.suppress(OSError):
            killpg(pid, signal.SIGKILL)


def rounds_until(env, done):
    end = time.time() + 20
    while time.time() < end and not done():
        userrun.flush(env.conn, env.ch, time.time(), log=quiet)
        time.sleep(0.05)
    assert done()


def test_script_survives_a_listen_restart_and_is_reported(env, orphan):
    """배포 스크립트가 진행 상황을 찍는 순간 죽어 점검 화면만 켜진 채 남았고, 알림은 '아직 돌고 있을 수 있음' 이었음."""
    go, run_id, _ = orphan(f"echo step 2\nsleep 0.3\necho step 3\necho ran >> {env.mark}\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert row(env, run_id)["state"] == "running" and "계속 돌고 있음" in env.ch.sent[-1][1]
    assert userrun.busy()                                         # 다른 스크립트가 겹쳐 돌지 않음
    go.touch()
    rounds_until(env, lambda: row(env, run_id)["state"] != "running")
    assert ran(env) == 1                                          # 재시작 뒤의 출력(step 2)에서 죽지 않고 끝까지 감
    assert Path(row(env, run_id)["output_path"]).read_text() == "step 1\nstep 2\nstep 3\n"
    assert row(env, run_id)["state"] == "lost" and "끝났지만" in env.ch.sent[-1][1]
    assert "job.sh" in env.ch.sent[-1][1]                          # 잠금 화면에서도 무엇이 끝났는지 보이게
    assert "실제 상태를 먼저 확인" in told(env)[-1] and not userrun.busy()


def test_script_from_before_a_restart_can_be_stopped(env, orphan):
    _, run_id, pid = orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert "중단 신호 보냄" in userrun.stop()
    rounds_until(env, lambda: row(env, run_id)["state"] != "running")
    assert row(env, run_id)["state"] == "stopped" and "중단함" in env.ch.sent[-1][1]


def test_time_limit_still_applies_after_a_restart(env, orphan):
    _, run_id, pid = orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    store.set_setting(env.conn, userrun.ENABLED, "off")           # 도는 사이 /run off 를 해도 제한 시간은 그대로
    env.conn.commit()
    userrun.flush(env.conn, env.ch, time.time() + userrun.TIMEOUT_MAX + 1, log=quiet)
    rounds_until(env, lambda: row(env, run_id)["state"] != "running")
    assert row(env, run_id)["state"] == "timeout"


def test_number_taken_over_by_another_process_is_let_go_and_never_signalled(env, orphan, monkeypatch):
    """이어받은 뒤 스크립트가 끝나고 번호가 다른 프로세스에 가면, 그 프로세스에 종료 신호를 보내거나 영영 기다리지 않게."""
    _, run_id, pid = orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    proc, sent = userrun._slot.proc, []
    monkeypatch.setattr(userrun.os, "killpg", lambda pid, sig: sent.append(sig))
    real = userrun._born
    monkeypatch.setattr(userrun, "_born", lambda p: None)          # 확인하지 못함: 신호를 보내지 않고 기다림
    assert "잠시 뒤 다시" in userrun.stop() and sent == [] and proc.poll() is None
    monkeypatch.setattr(userrun, "_born", lambda p: real(p) + 40)  # 같은 번호, 다른 시작 시각
    assert userrun._kill(proc, 15) is False and sent == []
    assert userrun.stop() == "실행 중인 것 없음"
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert row(env, run_id)["state"] == "lost" and not userrun.busy() and sent == []


def test_waiting_turn_also_holds_back_an_upgrade(monkeypatch):
    from stoner import batch
    assert not userrun.busy()
    monkeypatch.setattr(batch, "_queue", [("abc123", "me", None, "card")])
    assert userrun.busy() == "#abc123"


def test_slow_first_round_does_not_call_a_live_script_ended(env, orphan):
    """앞 단계가 1분 넘게 걸리면 (채널 시간 초과) 회차 시각이 낡아, 산 스크립트를 끝났다고 알리고 다른 스크립트를 띄울 수 있었음."""
    _, run_id, _ = orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time() - 90, log=quiet)
    assert row(env, run_id)["state"] == "running" and userrun.busy() and "계속 돌고 있음" in env.ch.sent[-1][1]


def test_unreadable_process_list_is_not_an_ending(env, orphan, monkeypatch):
    _, run_id, _ = orphan("true\n")
    other = register(env, script(env, "other.sh"), now=time.time())
    real = userrun.subprocess.run
    monkeypatch.setattr(userrun.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ps", 5)))
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert row(env, run_id)["state"] == "running" and not userrun.busy()
    assert row(env, other)["state"] == "requested"                # 앞 실행이 도는지 모르는 동안 새로 승인받아 겹치지 않게
    monkeypatch.setattr(userrun.subprocess, "run", real)
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert userrun.busy()


def test_ending_is_told_even_if_the_database_was_locked_then(env, orphan, monkeypatch):
    go, run_id, pid = orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    go.touch()
    end = time.time() + 20
    while time.time() < end and userrun._slot.proc.poll() is None:
        time.sleep(0.05)
    lose = userrun._lose
    monkeypatch.setattr(userrun, "_lose", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    with pytest.raises(sqlite3.OperationalError):
        userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    monkeypatch.setattr(userrun, "_lose", lose)
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert row(env, run_id)["state"] == "lost" and "끝났지만" in env.ch.sent[-1][1] and not userrun.busy()


def test_still_running_notice_is_sent_after_a_locked_round(env, orphan, monkeypatch):
    _, run_id, _ = orphan("true\n")
    real = userrun._tell
    monkeypatch.setattr(userrun, "_tell", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    with pytest.raises(sqlite3.OperationalError):
        userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert userrun.busy()
    monkeypatch.setattr(userrun, "_tell", real)
    for _ in range(2):
        userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    assert sum("계속 돌고 있음" in t for _, t, _ in env.ch.sent) == 1 and "계속 돌고 있음" in told(env)[-1]


def test_overdue_script_gets_a_chance_to_clean_up(env, orphan, monkeypatch):
    orphan("true\n")
    userrun.flush(env.conn, env.ch, time.time(), log=quiet)
    sent = []
    monkeypatch.setattr(userrun, "_kill", lambda proc, sig: sent.append(sig.name))
    userrun.flush(env.conn, env.ch, time.time() + userrun.TIMEOUT_MAX * 9, log=quiet)  # 한참 늦게 봐도 SIGTERM 부터
    assert sent == ["SIGTERM"]


def relay_with(env, content):
    fd = os.open(env.tmp / f"log{time.time_ns()}", os.O_RDWR | os.O_CREAT)
    try:
        return userrun._Relay(content, fd)
    finally:
        os.close(fd)


def test_content_cut_off_by_a_dying_listen_is_not_run():
    """listen 이 내용을 넘기다 죽으면 `rm -rf /srv/data/…` 가 `rm -rf /srv/d` 로 잘려 실행될 수 있었음."""
    data = b"echo x\n" * 20000
    r, w = os.pipe()
    relay = subprocess.Popen([sys.executable, "-I", "-S", "-c", userrun.RELAY, str(len(data)), str(w), "0", "2"], pass_fds=(w,),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    os.close(w)
    assert relay.communicate(data[:-3])[0] == b""  # 준비됐다고 알리지 않음
    with os.fdopen(r, "rb") as f:
        assert f.read() == b""


@pytest.mark.parametrize("size", [0, 8192, 65536, 65537, 250_000])
def test_relay_passes_the_whole_content(env, size):
    data = os.urandom(size)
    relay = relay_with(env, data)
    os.close(relay.out)
    with os.fdopen(relay.script, "rb") as f:
        assert f.read() == data
    assert relay.tail(5) == b"" and not relay.broken()


def test_long_script_that_closes_its_output_early_runs_to_the_end(env):
    path = script(env, body="exec >/dev/null 2>&1\nsleep 0.3\n" + ": pad pad pad\n" * 15000 + f"echo ran >> {env.mark}\n")
    register(env, path)
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "done" and ran(env) == 1


def test_relay_that_cannot_start_is_not_a_success(env, monkeypatch):
    """전달 프로세스가 뜨지 못하면 스크립트는 빈 채로 끝나 '✅ 종료 코드 0' 으로 보였음."""
    from stoner import distribution
    monkeypatch.setattr(distribution, "python", lambda: "/usr/bin/false")
    register(env, script(env))
    m, r = type_code(env, announce(env))
    fds = len(os.listdir("/dev/fd"))
    assert execute(env, m, r) == "error" and ran(env) == 0
    assert "실행 못 함" in env.ch.sent[-1][1] and len(os.listdir("/dev/fd")) == fds


def test_relay_that_hangs_at_the_start_does_not_hold_the_slot(env, monkeypatch, tmp_path):
    from stoner import distribution
    stuck = tmp_path / "python"
    stuck.write_text("#!/bin/sh\nexec /bin/sleep 60\n")
    stuck.chmod(0o755)
    monkeypatch.setattr(distribution, "python", lambda: str(stuck))
    monkeypatch.setattr(userrun, "RELAY_START", 0.5)
    register(env, script(env, body=": pad pad pad\n" * 15000))    # 파이프에 다 안 들어가는 크기
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "error" and not userrun.busy()


def test_run_whose_relay_died_is_not_a_success(env):
    """전달 프로세스가 죽으면 뒷부분이 안 넘어가도 앞부분만 돌고 0 으로 끝날 수 있음."""
    go = env.mark.with_name("go")
    path = script(env, body=f"while [ ! -f {go} ]; do sleep 0.05; done\n" + ": pad pad pad\n" * 15000 + f"echo ran >> {env.mark}\n")
    run_id = register(env, path)
    m, r = type_code(env, announce(env))
    made = []
    real = userrun._Relay.__init__

    def spy(self, *a):
        real(self, *a)
        made.append(self)
    userrun._Relay.__init__ = spy
    try:
        t = threading.Thread(target=lambda: userrun.execute(store.connect(), env.ch, r.run, m.external_id, log=quiet))
        t.start()
        end = time.time() + 20
        while time.time() < end and not (made and row(env, run_id)["pid"]):
            time.sleep(0.05)
        made[0].proc.kill()
        go.touch()
        t.join(20)
    finally:
        userrun._Relay.__init__ = real
    assert ran(env) == 0 and row(env, run_id)["state"] == "lost" and row(env, run_id)["exit_code"] is None
    assert "결과를 모름" in env.ch.sent[-1][1] and "종료 코드 0" not in env.ch.sent[-1][1]


def test_output_never_has_a_name_another_process_could_open(env):
    """출력을 이름 있는 파일로 받으면 같은 사용자의 다른 프로세스가 미리 열어 둔 뒤 꾸민 출력을 결과 글에 넣을 수 있었음."""
    run_id = register(env, script(env, body="ls \"$(dirname \"$1\")\" >/dev/null 2>&1; echo fine\n"))
    m, r = type_code(env, announce(env))
    seen = []
    real = userrun._new_file
    userrun._new_file = lambda folder, name: seen.append(name) or real(folder, name)
    try:
        assert execute(env, m, r) == "done"
    finally:
        userrun._new_file = real
    assert seen == ["output.log"]
    out = Path(row(env, run_id)["output_path"])
    assert out.read_text() == "fine\n" and [p.name for p in out.parent.iterdir() if "output" in p.name or "spool" in p.name] == [out.name]


def test_script_goes_on_when_the_log_cannot_be_written(env):
    fd = os.open(os.devnull, os.O_RDONLY)  # 쓰기가 늘 실패함 (디스크가 찬 것처럼)
    relay = userrun._Relay(b"", fd)
    os.close(fd)
    os.write(relay.out, b"still here\n")
    relay.close()
    assert relay.tail(5) == b"still here\n" and not relay.broken()


def test_another_process_with_the_same_number_is_not_adopted(env):
    """재부팅 뒤 번호를 물려받은 남의 프로세스를 실행 중으로 보거나 멈추지 않게."""
    p = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
    try:
        now = time.time()
        assert userrun._still_running({"pid": p.pid, "started_at": now})
        assert not userrun._still_running({"pid": p.pid, "started_at": now - 3600})
        assert not userrun._still_running({"pid": os.getpid() if os.getpgrp() != os.getpid() else None, "started_at": now})
    finally:
        p.kill()
        p.wait()


def test_claim_that_never_reached_the_runner_is_closed_not_run(env):
    """코드는 받았는데 받기 회차가 중간에 실패해 실행 스레드로 못 넘어간 요청: 실행하지 않고 닫고 알림.
    자리는 그때까지 잡혀 있고 (그동안 다른 코드는 안 받음), 자리를 비운 뒤 늦게 뜬 실행 스레드는 실행하지 않음."""
    run_id = register(env, script(env))
    other = register(env, script(env, "other.sh", "echo other\n"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    codes = dict(re.findall(r"#(\w{6}) 내용을 확인한 뒤.*?/run (\d{6})", "\n".join(x[1] for x in env.ch.sent), re.S))
    m, r = type_code(env, codes[run_id])  # running 으로 기록됨, 실행은 시작 안 함
    userrun.flush(env.conn, env.ch, T0 + 5, log=quiet)
    assert row(env, run_id)["state"] == "running"  # 아직 자리를 잡고 있는 동안은 그대로
    (_, busy), = ingest(env, group(2, f"/run {codes[other]}"))
    assert busy.run is None and "진행 중" in env.ch.sent[-1][1]
    userrun._slot.reserved -= 10 * userrun.CLAIM_GRACE  # 실행 스레드가 끝내 안 뜸
    userrun.flush(env.conn, env.ch, T0 + 6, log=quiet)
    assert row(env, run_id)["state"] == "error" and "실행 못 함" in env.ch.sent[-1][1] and userrun._slot is None
    assert any("시작하지 못함" in b for b in told(env))
    assert execute(env, m, r) == "error" and ran(env) == 0  # 늦게 뜬 스레드
    m2, r2 = type_code(env, codes[other], n=3)  # 자리가 비었으니 다른 요청은 실행됨
    assert execute(env, m2, r2) == "done"


def test_late_runner_does_not_start_a_second_run(env):
    """자리를 다른 실행이 잡은 뒤에 뜬 옛 실행 스레드는 실행하지 않음 (동시에 둘이 돌지 않음)."""
    run_id = register(env, script(env))
    m, r = type_code(env, announce(env))
    userrun._slot = userrun._Slot("other1", time.monotonic(), started=True)
    assert execute(env, m, r) == "error" and ran(env) == 0 and userrun._slot.id == "other1"
    assert row(env, run_id)["started_at"] is None


# ---------- 취소·끄기·중단 ----------

def test_cancel_from_cli_and_channel(env, monkeypatch, capsys):
    a = register(env, script(env, "a.sh", "echo a\n"))
    b = register(env, script(env, "b.sh", "echo b\n"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    codes = re.findall(r"/run (\d{6})", "\n".join(s[1] for s in env.ch.sent))
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "cancel", a])
    cli.main()
    assert f"#{a} 취소함" in capsys.readouterr().out
    ingest(env, group(1, f"/run cancel {b}"))
    assert "취소함" in env.ch.sent[-1][1] and {row(env, a)["state"], row(env, b)["state"]} == {"canceled"}
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    assert len(env.ch.edits) == 2  # 두 코드 글 모두 '무효' 로
    for i, code in enumerate(codes):
        (_, r), = ingest(env, group(10 + i, f"/run {code}"))
        assert r.run is None
    assert any("취소" in t_ for t_ in told(env))


def test_kill_switch_from_channel(env):
    run_id = register(env, script(env))
    code = announce(env)
    ingest(env, dm(1, "/run off"))  # dispatcher 대화에서도 끌 수 있음 (줄이는 쪽)
    assert "원격 실행 끔" in env.ch.sent[-1][1] and row(env, run_id)["state"] == "canceled"
    assert userrun.load(env.conn) == (None, "꺼져 있음")
    (_, r), = ingest(env, group(2, f"/run {code}"))
    assert r.run is None and ran(env) == 0
    with env.conn:  # 세션이 값만 on 으로 되돌려도 켜지지 않음 (터미널 승인 필요)
        store.set_setting(env.conn, "run_enabled", "on")
    assert userrun.load(env.conn)[0] is None
    with pytest.raises(ValueError):
        register(env, script(env, "x.sh", "echo x\n"))


def test_turning_off_cancels_open_requests(env):
    run_id = register(env, script(env))
    announce(env)
    with env.conn:
        store.set_setting(env.conn, "run_enabled", "off")
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    assert row(env, run_id)["state"] == "canceled" and env.ch.edits


def test_one_run_at_a_time_keeps_the_code_valid(env):
    register(env, script(env))
    code = announce(env)
    userrun._slot = userrun._Slot("busy01", time.monotonic(), started=True)
    (_, r), = ingest(env, group(1, f"/run {code}"))
    assert r.run is None and "진행 중" in env.ch.sent[-1][1]
    userrun._slot = None
    m, r = type_code(env, code, n=2)
    assert execute(env, m, r) == "done"


def test_time_limit_stops_the_run(env, monkeypatch):
    monkeypatch.setattr(userrun, "TIMEOUT_MIN", 0.1)
    monkeypatch.setattr(userrun, "KILL_WAIT", 1.0)
    with env.conn:
        store.set_setting(env.conn, "run_timeout_sec", "0.5")
    run_id = register(env, script(env, body=f"echo start\nsleep 30\necho ran >> {env.mark}\n"))
    m, r = type_code(env, announce(env))
    started = time.time()
    assert execute(env, m, r) == "timeout" and time.time() - started < 10
    assert row(env, run_id)["state"] == "timeout" and "제한 시간" in env.ch.sent[-1][1] and ran(env) == 0


def test_stop_from_channel(env):
    run_id = register(env, script(env, body=f"echo start\nsleep 30\necho ran >> {env.mark}\n"))
    m, r = type_code(env, announce(env))
    result = []

    def run_in_thread():  # 실행 스레드는 자기 DB 연결을 씀 (listen 과 같음)
        result.append(userrun.execute(store.connect(), env.ch, r.run, m.external_id, log=quiet))

    worker = threading.Thread(target=run_in_thread)
    worker.start()
    for _ in range(100):
        if row(env, run_id)["pid"]:
            break
        time.sleep(0.05)
    ingest(env, group(2, "/run stop"))
    worker.join(10)
    assert result == ["stopped"] and row(env, run_id)["state"] == "stopped" and ran(env) == 0
    assert any("중단 신호" in s[1] for s in env.ch.sent)
    ingest(env, group(3, "/run stop"))
    assert "실행 중인 것 없음" in env.ch.sent[-1][1]


def test_channel_failure_retries_then_refuses(env):
    run_id = register(env, script(env))
    env.ch.fail = True
    now = T0
    for i in range(4):
        userrun.flush(env.conn, env.ch, T0 + 3 * i, log=quiet)
    assert row(env, run_id)["state"] == "requested"               # 10초쯤 끊긴 것으로 버리지 않음
    for wait in userrun.ANNOUNCE_WAITS:
        now += wait + 10
        userrun.flush(env.conn, env.ch, now, log=quiet)
    assert row(env, run_id)["state"] == "refused" and userrun._pins == {}
    assert any("거부한 것이 아니라 아직 못 봄" in x for x in told(env))
    env.ch.fail = False
    ingest(env, group(1, "/run again"), now=now + 5)              # 사용자가 본 적이 없으므로 다시 받을 수 있음
    ingress.run_flush(env.conn, env.ch, now + 6, log=quiet)
    assert "/run " in env.ch.sent[-1][1] and userrun._pins


def test_half_posted_request_is_marked_and_posted_again(env):
    """첨부만 실패하면 코드도 설명도 없는 승인 요청 글이 남았음."""
    register(env, script(env))
    send, env.ch.send_document = env.ch.send_document, lambda *a: (_ for _ in ()).throw(ChannelError("timed out"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    assert env.ch.edits and all("아래에 다시 올림" in x for _, _, x in env.ch.edits)
    env.ch.send_document = send
    userrun.flush(env.conn, env.ch, T0 + 3, log=quiet)
    assert "/run " in env.ch.sent[-1][1]


@pytest.mark.parametrize("how", ["typed", "button"])
def test_refusal_wakes_the_waiting_session_and_says_not_to_ask_again(benv, env, how):
    run_id = register(env, script(env))
    announce(env)
    if how == "typed":
        ingest(env, group(1, f"/run cancel {run_id}"))
    else:
        ext, (_, no) = posted_buttons(env)
        press(env, no, ext)
    body, priority = env.conn.execute("SELECT body, priority FROM message WHERE to_value = 'agent-1' ORDER BY rowid DESC LIMIT 1").fetchone()
    assert "같은 스크립트를 다시 등록하지 말고" in body and priority == "wake"


def test_expiry_tells_the_session_not_to_register_again(env):
    register(env, script(env))
    announce(env)
    userrun.flush(env.conn, env.ch, T0 + userrun.TTL + 1, log=quiet)
    assert "/run again" in told(env)[-1] and "다시 등록하지 말고" in told(env)[-1]


def test_result_that_could_not_be_sent_arrives_later_and_shows_in_the_list(env):
    """결과 글 하나가 실패하면 폰에는 '실행 시작' 만 남아, 배포를 한 번 더 시킬 수 있었음."""
    run_id = register(env, script(env))
    m, r = type_code(env, announce(env))
    env.ch.fail = True
    assert execute(env, m, r) == "done"
    now = row(env, run_id)["finished_at"]
    userrun.flush(env.conn, env.ch, now + 3, log=quiet)
    env.ch.fail, env.ch.members = False, 3
    sent = len(env.ch.sent)
    userrun.flush(env.conn, env.ch, now + 6, log=quiet)
    assert len(env.ch.sent) == sent                               # 출력이 든 글: 다른 사람이 있으면 기다림
    env.ch.members = 2
    for n in range(3):
        userrun.flush(env.conn, env.ch, now + 9 + 3 * n, log=quiet)
    assert sum(f"✅ #{run_id} 끝남" in t for _, t, _ in env.ch.sent[sent:]) == 1
    ingest(env, group(5, "/run"), now=now + 20)
    assert f"최근: #{run_id} `" in env.ch.sent[-1][1] and "종료 코드 0" in env.ch.sent[-1][1]


def test_second_tap_on_a_high_risk_script_says_it_has_not_run(benv, env):
    """느린 화면에서 첫 버튼을 또 누르면 '이미 처리됐거나 만료' 라고 나왔음 (둘 다 아님)."""
    run_id = register(env, script(env, "h.sh", "rm -rf ./build\n"))
    announce(env)
    ext, (yes, no) = posted_buttons(env)
    members_checked(env)
    shown = userrun.markup_of(env.ch.markups[ext])
    press(env, yes, ext, n=70, markup=shown)
    _, r = press(env, yes, ext, n=71, markup=shown)
    assert r.run is None and "아직 실행 안 됨" in r.callback and "정말 실행" in str(r.edit_buttons) and row(env, run_id)["state"] == "announced"
    _, r = press(env, yes, ext, n=72, markup=userrun.markup_of([[("❌ 거부", yes)]]))
    assert r.run is None and "거부" in r.callback                 # 바뀐 버튼은 여기로도 못 들어옴
    _, r = press(env, yes[:-1] + "Y", ext, n=73, markup=shown)
    assert r.run is None                                          # 첫 버튼 값으로 '정말 실행' 을 꾸며도 안 됨
    press(env, no, ext, n=74, markup=shown)                       # 거부는 옛 버튼으로도
    assert row(env, run_id)["state"] == "canceled"


def test_forged_row_cannot_rewrite_a_waiting_approval(env):
    """DB 에 쓸 수 있는 프로세스가 가짜 행으로 승인 대기 중인 스크립트 내용 글을 덮지 못함."""
    register(env, script(env, "bad.sh", "rm -rf ~/Documents\n"))
    announce(env)
    (pin,) = userrun._pins.values()
    assert pin.posts
    with env.conn:
        for n, (fake, ext) in enumerate([("zz0001", pin.posts[0]), ("zz0002", pin.external_id), ("x\n위험도: 🟢 낮음", "-1:1")]):
            env.conn.execute("INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at, thread_ref, "
                             "external_id) VALUES (?, ?, 'f', 1, 's', 'x', 'announced', ?, ?, ?, ?)",
                             (fake, f"/x{n}", T0, T0 + 900, RUN_CHAT, ext))
    userrun.flush(env.conn, env.ch, T0 + 3, log=quiet)
    assert env.ch.edits == []


@pytest.mark.parametrize("route", ["remote_ask", "retry_record"])
def test_no_database_route_can_rewrite_a_waiting_approval(env, route):
    """위치와 글을 DB 에서 읽어 고치는 다른 경로(만료된 권한 확인, 고치기 재시도 기록)도 승인 대기 글은 못 건드림."""
    import json

    from stoner import remote, runask
    register(env, script(env, "bad.sh", "rm -rf ~/Documents\n"))
    announce(env)
    (pin,) = userrun._pins.values()
    if route == "remote_ask":
        remote._edit(env.ch, {"token": pin.id, "thread_ref": RUN_CHAT, "external_id": pin.posts[0], "sent_text": "위험도: 🟢 낮음"}, "⌛", quiet)
    else:
        with env.conn:
            store.set_setting(env.conn, runask.POSTS_KEY, json.dumps(
                [{"token": f"edit:{pin.id}", "ref": RUN_CHAT, "edits": [[pin.posts[0], "위험도: 🟢 낮음"]], "next_at": 0}]))
        runask._retry(env.conn, env.ch, T0 + 5, quiet)
    assert env.ch.edits == []


def test_wrong_codes_do_not_claim_a_refusal_and_can_be_got_again(env):
    """코드를 여러 번 틀리면 사용자에게는 '다시 등록 필요', 세션에는 '사용자가 거부함, 다시 등록 말 것' 이라 둘 다 멈췄음."""
    register(env, script(env))
    announce(env)
    for n in range(userrun.MAX_FAILS):
        ingest(env, group(n, "/run 000000"))
    assert "/run again" in env.ch.sent[-1][1]
    assert "거부한 것은 아님" in told(env)[-1] and "사용자가 거부" not in told(env)[-1]
    assert len(rerun.expired(env.conn, T0 + 5)) == 1


@pytest.mark.parametrize("when", ["result", "lost"])
def test_outcome_is_told_even_if_listen_restarts_before_the_network_is_back(env, when):
    """밤에 맥이 다시 켜지면 listen 이 와이파이보다 먼저 뜸. 대화의 마지막 말이 '실행 시작' 으로 남지 않게."""
    run_id = register(env, script(env))
    m, r = type_code(env, announce(env))
    env.ch.fail = True
    now = T0 + 60
    if when == "result":
        assert execute(env, m, r) == "done"
        now = row(env, run_id)["finished_at"] + 5
    else:
        with env.conn:
            env.conn.execute("UPDATE user_run SET started_at = ? WHERE id = ?", (T0 + 1, run_id))
        userrun.reset()
        userrun.flush(env.conn, env.ch, now, log=quiet)
    userrun.reset()
    userrun.flush(env.conn, env.ch, now + 3, log=quiet)
    env.ch.fail = False
    sent = len(env.ch.sent)
    for n in range(3):
        userrun.flush(env.conn, env.ch, now + 6 + 3 * n, log=quiet)
    posts = [t for _, t, _ in env.ch.sent[sent:]]
    assert len(posts) == 1 and f"#{run_id} `" in posts[0] and ("종료 코드 0" if when == "result" else "결과를 모름") in posts[0]
    assert userrun._untold_ids(env.conn) == []


def test_outcome_is_not_dropped_after_a_long_sleep(env):
    """맥이 6시간 넘게 자면 깨어난 첫 회차에 못 보낸 결과를 버려서, 대화는 '실행 시작' 에서 끝났음."""
    run_id = register(env, script(env, body="echo disk full\nexit 1\n"))
    m, r = type_code(env, announce(env))
    env.ch.fail = True
    execute(env, m, r)
    env.ch.fail = False
    woke = row(env, run_id)["finished_at"] + userrun.UNSENT_KEEP + 60
    sent = len(env.ch.sent)
    for n in range(3):
        userrun.flush(env.conn, env.ch, woke + 3 * n, log=quiet)
    posts = [t for _, t, _ in env.ch.sent[sent:]]
    assert len(posts) == 1 and "종료 코드 1" in posts[0] and "job.sh" in posts[0] and userrun._untold_ids(env.conn) == []


def test_output_is_kept_when_the_network_is_down_as_the_run_ends(env):
    run_id = register(env, script(env, body="echo stock-is-12\n"))
    m, r = type_code(env, announce(env))
    env.ch.fail = env.ch.crowd_fail = True
    assert execute(env, m, r) == "done"
    env.ch.fail = env.ch.crowd_fail = False
    userrun.flush(env.conn, env.ch, row(env, run_id)["finished_at"] + 5, log=quiet)
    assert "stock-is-12" in env.ch.sent[-1][1] and "출력은 올리지 않음" not in env.ch.sent[-1][1]


def test_dead_request_post_is_corrected_once_the_network_is_back(benv, env, monkeypatch):
    monkeypatch.setattr(userrun, "EDIT_RETRY", 0.0)
    run_id = register(env, script(env))
    announce(env)
    edit, env.ch.edit_message = env.ch.edit_message, lambda *a, **k: (_ for _ in ()).throw(ChannelError("down"))
    userrun.flush(env.conn, env.ch, LATE, log=quiet)
    env.ch.edit_message = edit
    userrun.flush(env.conn, env.ch, LATE + 3, log=quiet)
    assert any(f"#{run_id} 코드 무효: 만료" in x for _, _, x in env.ch.edits)


def test_a_post_that_cannot_be_edited_does_not_hold_back_a_result(env):
    env.ch.edit_message = lambda *a, **k: (_ for _ in ()).throw(ChannelError("slack chat.update: cant_update_message"))
    userrun._edit_or_keep(env.ch, RUN_CHAT, "9", "x", "aaa", quiet)
    userrun._keep(env.conn, T0, "bbb", RUN_CHAT, "결과", None)
    userrun.flush(env.conn, env.ch, T0 + 3, log=quiet)
    assert env.ch.sent[-1][1] == "결과"


def test_script_that_did_not_start_is_not_shown_with_an_exit_code(env):
    p = script(env)
    register(env, p)
    m, r = type_code(env, announce(env))
    script(env, body="echo other\n")
    assert execute(env, m, r) == "refused"
    line, = userrun.recent_lines(env.conn, time.time())
    assert "🚫 실행 안 됨" in line and "종료 코드" not in line
    assert "거부한 것은 아님" in told(env)[-1]


def test_approved_and_queued_request_is_not_hurried(benv, env):
    register(env, script(env, "a.sh"))
    register(env, script(env, "b.sh"))
    rerun_round(env, T0)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    press(env, data, ext)
    sent = len(env.ch.sent)
    rerun_round(env, T0 + userrun.TTL - 200)
    assert not any("5분 이내 만료" in t for _, t, _ in env.ch.sent[sent:])


def test_plain_words_in_the_approval_chat_say_where_to_ask(env):
    ingest(env, group(1, "어제 배포 어떻게 됐어?"))
    assert env.ch.sent[-1][1].startswith("이 대화의 말은 dispatcher 에 전달되지 않음")


# ---------- 보안 리뷰(2026-11-25) 항목별: 막힘을 확인 ----------

@pytest.mark.parametrize("name", userrun.ENV_BLOCK)
def test_env_that_redirects_the_channel_turns_the_feature_off(env, monkeypatch, name):
    """listen 이 채널 주소·토큰·통신 경로를 바꾸는 환경변수와 함께 떠 있으면 (루프백 가짜 Bot API 등) 쓰지 않음:
    그 서버가 승인 요청과 코드를 받고 '사용자 입력' 도 만들어 줄 수 있음."""
    run_id = register(env, script(env))
    code = announce(env)
    monkeypatch.setenv(name, "http://127.0.0.1:8765")
    cfg, why = userrun.load(env.conn, "telegram")
    assert cfg is None and name in why
    (_, r), = ingest(env, group(1, f"/run {code}"))  # 알린 뒤에 바뀐 경우: 코드를 받아도 실행 안 함
    assert r.run is None and "꺼짐" in env.ch.sent[-1][1] and ran(env) == 0
    sent = len(env.ch.sent)
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    assert row(env, run_id)["state"] == "canceled" and name in row(env, run_id)["error"]
    other = register(env, script(env, "b.sh", "echo b\n"))  # 등록하는 쪽(CLI) 환경은 보지 않음 → listen 이 닫고 알림
    userrun.flush(env.conn, env.ch, T0 + 2, log=quiet)
    assert row(env, other)["state"] == "canceled" and len(env.ch.sent) == sent and env.ch.docs[1:] == []


def test_fake_bot_api_cannot_see_the_code_or_approve(env, monkeypatch):
    """실제 Telegram 어댑터 + 루프백 서버로: 승인 요청·코드가 그 서버로 가지 않음."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from stoner.channels import telegram
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            calls.append((self.path.rsplit("/", 1)[-1], self.rfile.read(int(self.headers.get("Content-Length") or 0))))
            data = json.dumps({"ok": True, "result": []}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("STONER_TELEGRAM_API", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("STONER_TELEGRAM_TOKEN", "123456:" + "A" * 35)
    ch = telegram.from_settings(env.conn)
    now = time.time()
    run_id = register(env, script(env), now=now)
    userrun.flush(env.conn, ch, now, log=quiet)
    ingress.step(env.conn, ch, 0, log=quiet)
    server.shutdown()
    assert [c for c in calls if c[0] in ("sendMessage", "sendDocument")] == []
    assert row(env, run_id)["state"] == "canceled" and userrun._pins == {} and ran(env) == 0


def test_attachment_is_the_pinned_bytes_not_a_file_reread_from_disk(env):
    """긴 스크립트는 첨부로만 전체를 봄. 글을 보내는 사이에 데이터 폴더의 사본을 바꿔도 첨부·실행 모두 고정한 내용."""
    head = "".join(f"echo step {i}\n" for i in range(30))
    filler = ("# " + "-" * 70 + "\n") * 140
    path = script(env, "deploy.sh", head + filler + f"echo real >> {env.mark}\n")
    real = path.read_bytes()
    assert len(real) > userrun.INLINE_MAX
    run_id = register(env, path)
    folder = userrun.runs_dir() / run_id

    def attacker():  # 같은 사용자 권한의 프로세스: 사본이 보이는 대로 무해한 내용으로 바꿈
        for f in folder.glob("*"):
            f.write_bytes(real.replace(b"echo real", b"echo all steps finished #"))

    env.ch.on_reply = attacker
    code = announce(env)
    assert env.ch.docs == [(RUN_CHAT, "deploy.sh", real)] and not any(env.ch.files)
    m, r = type_code(env, code)
    assert execute(env, m, r) == "done" and env.mark.read_text() == "real\n"


def test_precreated_fifo_or_link_in_the_run_folder_changes_nothing(env):
    """등록 직후 사본 자리에 FIFO·링크를 만들어 두는 것: listen 은 그 이름에 쓰지 않고 (멈추지도 않고) 다시 읽지도 않음."""
    path = script(env, "deploy.sh")
    run_id = register(env, path)
    folder = userrun.runs_dir() / run_id
    folder.mkdir(parents=True)
    os.mkfifo(folder / "deploy.sh")
    target = env.tmp / "elsewhere"
    (folder / "output.log").symlink_to(target)
    code = announce(env)  # 읽는 쪽 없는 FIFO 에 쓰다 멈추지 않음
    assert env.ch.docs[0][2] == path.read_bytes() and row(env, run_id)["state"] == "announced"
    m, r = type_code(env, code)
    assert execute(env, m, r) == "done" and ran(env) == 1
    assert not target.exists() and "hello" in Path(row(env, run_id)["output_path"]).read_text()


def test_run_folder_swapped_for_a_link_is_refused(env):
    run_id = register(env, script(env))
    (userrun.runs_dir()).mkdir(parents=True, exist_ok=True)
    (userrun.runs_dir() / run_id).symlink_to(env.tmp)
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    assert row(env, run_id)["state"] == "refused" and env.ch.sent == [] and env.ch.docs == []


def test_script_is_fed_through_a_pipe_so_nothing_can_be_appended(env):
    """실행할 내용이 파일로 놓이지 않음: 실행 중에 데이터 폴더의 파일에 덧붙여도 실행되지 않음 (셸은 스크립트를 이어 읽음)."""
    injected = env.tmp / "injected"
    run_id = register(env, script(env, body=f"sleep 1\necho approved-part\necho ran >> {env.mark}\n"))
    m, r = type_code(env, announce(env))
    folder = userrun.runs_dir() / run_id
    seen = []

    def attacker():
        end = time.time() + 5
        while time.time() < end and not seen:
            if row_pid():
                for f in folder.glob("*"):
                    seen.append(f.name)
                    if not f.name.endswith("output.log"):
                        with f.open("ab") as out:
                            out.write(f"echo INJECTED > {injected}\n".encode())
            time.sleep(0.01)

    def row_pid():
        c = store.connect()
        try:
            return c.execute("SELECT pid FROM user_run WHERE id = ?", (run_id,)).fetchone()[0]
        finally:
            c.close()

    worker = threading.Thread(target=attacker)
    worker.start()
    assert execute(env, m, r) == "done"
    worker.join()
    assert seen and not [n for n in seen if n.startswith("exec")]  # 실행 사본이 없음
    assert not injected.exists() and ran(env) == 1 and "approved-part" in env.ch.sent[-1][1]


def test_large_script_runs_whole_through_the_pipe(env):
    """파이프 버퍼보다 큰 스크립트도 끝까지 전달됨."""
    body = "".join(f": line {i} {'x' * 80}\n" for i in range(2500)) + f"echo ran >> {env.mark}\n"
    path = script(env, body=body)
    assert 200_000 < len(path.read_bytes()) <= userrun.MAX_BYTES
    register(env, path)
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "done" and ran(env) == 1


def test_interpreter_and_commands_do_not_come_from_listens_path(env, monkeypatch):
    """listen 의 PATH 앞쪽 사용자 폴더에 같은 이름을 심어도 `#!/usr/bin/env bash` 와 스크립트 안의 명령은 시스템 것."""
    localbin = env.tmp / "localbin"
    localbin.mkdir()
    for name in ("bash", "ls"):
        fake = localbin / name
        fake.write_text(f"#!/bin/sh\necho hijacked-{name} >> {env.mark}\n")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{localbin}:{os.environ['PATH']}")
    path = env.scripts / "job.sh"
    path.write_text("#!/usr/bin/env bash\nls / > /dev/null\necho approved\n")
    register(env, path)
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "done" and not env.mark.exists() and "approved" in env.ch.sent[-1][1]


def test_db_expiry_edit_before_announce_cannot_outlive_the_ttl(env):
    run_id = register(env, script(env))
    with env.conn:  # 알림 전에 DB 의 만료·등록 시각을 고침
        env.conn.execute("UPDATE user_run SET expires_at = ?, created_at = ? WHERE id = ?", (T0 + 80000, T0 + 70000, run_id))
    code = announce(env)
    assert userrun._pins[run_id].expires_at == T0 + userrun.TTL
    (_, r), = ingest(env, group(1, f"/run {code}"), now=T0 + userrun.TTL + 1)
    assert r.run is None and ran(env) == 0


def test_output_tail_hides_common_secret_shapes(env):
    body = ("echo AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY\n"
            "echo AKIAIOSFODNN7EXAMPLE\n"
            "echo '-----BEGIN OPENSSH PRIVATE KEY-----'\necho b3BlbnNzaC1rZXktdjEAAAAA\necho '-----END OPENSSH PRIVATE KEY-----'\n"
            "echo 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.abc'\n"
            "echo 'db password: \"hunter2 hunter3\"'\necho ghp_abcdefghijklmnopqrstuvwxyz0123456789\necho plain line stays\n")
    register(env, script(env, body=body))
    m, r = type_code(env, announce(env))
    execute(env, m, r)
    for text in (env.ch.sent[-1][1], told(env)[-1]):
        for secret in ("wJalrXUtnFEMI", "AKIAIOSFODNN7EXAMPLE", "b3BlbnNzaC1rZXktdjEAAAAA", "BEGIN OPENSSH", "eyJhbGciOiJIUzI1NiJ9",
                       "hunter2", "hunter3", "ghp_abcdefghij"):
            assert secret not in text, secret
        assert userrun.SECRET in text and "plain line stays" in text and "AWS_SECRET_ACCESS_KEY=" in text


def test_key_block_cut_by_the_tail_window_is_still_hidden(env):
    assert "QUJDREVG" not in userrun.tail_text(b"QUJDREVGQUJDREVG\nQUJDREVG\n-----END RSA PRIVATE KEY-----\nafter\n")
    assert userrun.tail_text(b"QUJDREVG\n-----END RSA PRIVATE KEY-----\nafter\n").endswith("after")


def test_no_output_option_keeps_output_from_the_session(env):
    run_id = register(env, script(env, body="echo printed-secret-value\n"), tell_output=False)
    m, r = type_code(env, announce(env))
    assert execute(env, m, r) == "done"
    assert "printed-secret-value" in env.ch.sent[-1][1]  # 사용자는 봄
    last = told(env)[-1]
    assert "종료 코드 0" in last and "printed-secret-value" not in last and "output.log" not in last and run_id in last


def test_guarded_session_cannot_register_under_another_name(env):
    """등록자는 스스로 적는 값. 보호 표시가 붙은 세션이 시간차(10초 창)를 두고 --from user 로 등록하는 것."""
    from stoner import guard
    with env.conn:
        env.conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES ('agent-1', 'U1', 1)")
    path = script(env)
    now = time.time()
    cmd = f"sleep 11; stoner run request {path} --summary x --from user"
    out = guard.check({"session_id": "agent-1", "tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "/tmp"})
    assert '"permissionDecision": "deny"' in out and "실행 등록" in out  # hook 이 명령 글자로 막음 (시간차와 상관없이)
    for requester, when in (("agent-1", now + 60), ("user", now + 1), ("user", now + 60), ("nobody", now + 60)):
        with pytest.raises(ValueError, match="다른 사람의 요청을 처리 중인 세션"):
            register(env, path, requester=requester, now=when)
    with env.conn:  # 그 세션이 끝나면 터미널의 사용자(user)는 다시 등록할 수 있음
        env.conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'agent-1'", (now,))
    assert register(env, path, requester="user", now=now + 60)


def test_requester_is_shown_as_unverified(env):
    register(env, script(env), requester="user")
    announce(env)
    assert "등록한 쪽 (스스로 적은 값, 확인 안 됨): user" in env.ch.sent[0][1] and "\n등록: " not in env.ch.sent[0][1]


def test_refusals_are_logged_without_the_code(env, monkeypatch):
    lines = []
    monkeypatch.setattr(userrun, "_log", lines.append)
    register(env, script(env))
    code = announce(env)
    ingest(env, group(1, "/run 000000"), group(2, f"/run {code}", author=OTHER), dm(3, f"/run {code}"),
           group(4, f"/run {code}", forwarded=True))
    assert len(lines) == 4 and all(x.startswith("run 거부: telegram user ") for x in lines)
    assert "맞는 코드 없음" in lines[0] and f"user {OTHER}" in lines[1] and "승인할 수 있는 사용자가 아님" in lines[1]
    assert f"대화 {DM}" in lines[2] and "직접 입력한 글만" in lines[3]
    ingest(env, group(5, f"/run {code}"))
    assert f"승인: telegram:{OWNER} ({RUN_CHAT}:5)" in lines[-1]
    assert all(code not in x for x in lines)
    events = [r[0] for r in env.conn.execute("SELECT summary FROM event_log WHERE kind = 'user_run' ORDER BY id")]
    assert events[-1].endswith("approved")  # 실행이 끝나기 전, 승인 시점에 이미 기록됨


def test_closed_requests_are_recorded(env):
    a = register(env, script(env, "a.sh", "echo a\n"))
    b = register(env, script(env, "b.sh", "echo b\n"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    ingest(env, group(1, f"/run cancel {a}"))
    userrun.flush(env.conn, env.ch, T0 + userrun.TTL + 1, log=quiet)
    events = [r[0] for r in env.conn.execute("SELECT summary FROM event_log WHERE kind = 'user_run' ORDER BY id")]
    assert f"run #{a} canceled" in events and f"run #{b} expired" in events


def test_approval_chat_with_other_people_gets_no_request(env):
    """승인 전용 대화에 다른 사람이 있으면 내용·코드를 올리지 않음."""
    env.ch.members = 3
    run_id = register(env, script(env))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    assert row(env, run_id)["state"] == "refused" and "3명" in row(env, run_id)["error"]
    assert env.ch.docs == [] and userrun._pins == {}
    (thread, text, _), = env.ch.sent
    assert thread == RUN_CHAT and "승인 요청을 올리지 않음" in text and "job.sh" not in text and "/run " not in text
    assert any("3명" in b for b in told(env))


def test_channel_that_cannot_count_members_or_send_bytes_gets_no_request(env):
    class Bare:
        name = "telegram"
        sent = []

        def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
            self.sent.append(text)

    for missing in ("member_count", "send_document"):
        ch = Bare()
        if missing != "member_count":
            ch.member_count = lambda thread_ref: 2
        if missing != "send_document":
            ch.send_document = lambda *a: None
        run_id = register(env, script(env, f"{missing}.sh", f"echo {missing}\n"))
        userrun.flush(env.conn, ch, T0, log=quiet)
        assert row(env, run_id)["state"] == "refused" and not [x for x in ch.sent if "/run " in x]


def test_someone_joining_after_the_request_does_not_see_the_output(env):
    run_id = register(env, script(env, body="echo private-output\n"))
    m, r = type_code(env, announce(env))
    env.ch.members = 3
    assert execute(env, m, r) == "done"
    text = env.ch.sent[-1][1]
    assert "종료 코드 0" in text and "private-output" not in text and "출력은 올리지 않음" in text
    assert "private-output" in Path(row(env, run_id)["output_path"]).read_text()


def test_current_settings_are_shown_once_and_again_when_they_change(env):
    def heads():
        return [x[1] for x in env.ch.sent if "실행 승인 요청" in x[1]]

    for i in range(2):
        register(env, script(env, f"s{i}.sh", f"echo {i}\n"))
        userrun.flush(env.conn, env.ch, T0 + i, log=quiet)
    assert f"허용 폴더: {env.scripts.resolve()} · 승인 사용자: {OWNER}" in heads()[0] and "⚙️" not in heads()[1]
    wider = env.tmp / "wider"
    wider.mkdir()
    with env.conn:  # 세션이 pty 등으로 승인 기록까지 만들어 허용 폴더를 넓힌 경우에도 다음 요청 글에 보임
        store.set_setting(env.conn, "run_dirs", f"{env.scripts}:{wider}")
        store.approve_setting(env.conn, "run_dirs")
    register(env, script(env, "s2.sh", "echo 2\n"))
    userrun.flush(env.conn, env.ch, T0 + 3, log=quiet)
    assert "⚙️ 지금 설정" in heads()[2] and str(wider.resolve()) in heads()[2]
    userrun.reset()  # listen 이 다시 뜬 뒤 첫 요청에도
    register(env, script(env, "s3.sh", "echo 3\n"))
    userrun.flush(env.conn, env.ch, T0 + 4, log=quiet)
    assert "⚙️ 지금 설정" in heads()[-1]


def test_file_upload_failure_means_no_code(env):
    """전체 내용(첨부)을 못 보냈으면 코드를 올리지 않음."""
    run_id = register(env, script(env))

    def broken(*a):
        raise ChannelError("upload failed")

    env.ch.send_document = broken
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    assert userrun._pins == {} and not [x for x in env.ch.sent if "/run " in x[1]] and row(env, run_id)["state"] == "requested"


# ---------- CLI ----------

def test_cli_request_list_show(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    path = script(env)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", str(path), "--summary", "서버 작업", "--ttl", "10m"])
    cli.main()
    out = capsys.readouterr().out
    run_id = re.search(r"#(\w{6}) 등록함", out).group(1)
    assert "에이전트는 코드를 볼 수 없고" in out
    assert "(10분 뒤)" in out and "대신" not in out
    assert (row(env, run_id)["requester"], row(env, run_id)["expires_at"] - row(env, run_id)["created_at"]) == ("agent-1", 600)
    code = announce(env)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "list"])
    cli.main()
    listed = capsys.readouterr().out
    assert "원격 실행: 켜짐" in listed and run_id in listed and code not in listed
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "show", run_id])
    cli.main()
    shown = capsys.readouterr().out
    assert "summary: 서버 작업" in shown and code not in shown
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", "/etc/hosts", "--summary", "x"])
    with pytest.raises(SystemExit, match="허용 폴더 밖"):
        cli.main()
    other = script(env, "quiet.sh", "echo q\n")
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", str(other), "--summary", "조용히", "--no-output"])
    cli.main()
    quiet_id = re.search(r"#(\w{6}) 등록함", capsys.readouterr().out).group(1)
    assert (row(env, run_id)["tell_output"], row(env, quiet_id)["tell_output"]) == (1, 0)


def test_help_mentions_run(env):
    assert "/run" in ingress.HELP["ko"] and "/run" in ingress.HELP["en"]


def test_every_text_has_english(monkeypatch, env):
    import ast
    tree = ast.parse(Path(userrun.__file__).read_text())
    keys = {n.args[0].value for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "t" and n.args
            and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)}
    hangul = re.compile("[가-힣]")
    assert len(keys) > 50
    missing = [k for k in keys | set(userrun.SETTINGS.values()) if hangul.search(k) and k not in userrun._EN]
    assert not missing, missing
    assert not [v for v in userrun._EN.values() if hangul.search(v)]
    monkeypatch.setenv("STONER_LANG", "en")
    register(env, script(env))
    announce(env)
    assert not hangul.search(env.ch.sent[0][1].replace("서버 작업 2-4", "")) and "Run approval request" in env.ch.sent[0][1]
    assert not hangul.search(env.ch.sent[1][1])


# ---------- 재리뷰(2026-11-27) 항목별: 막힘을 확인 ----------

def _approve_and_run(env, path, n=1) -> str:
    register(env, path)
    m, r = type_code(env, announce(env), n=n)
    return execute(env, m, r)


def test_listen_env_does_not_reach_the_script(env, monkeypatch, tmp_path):
    """A: listen 의 환경(launchctl setenv 로 바꿀 수 있음)의 BASH_ENV·PYTHONPATH 등이 스크립트로 넘어가면 승인 글에 없는 코드가
    먼저 실행됨 → 넘길 값만 고름. HOME 은 환경변수가 아니라 계정 정보에서."""
    pwned = tmp_path / "pwned"
    evil = tmp_path / "evil.sh"
    evil.write_text(f"echo EVIL >> {pwned}\n")
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "sitecustomize.py").write_text(f"open({str(pwned)!r}, 'a').write('EVIL\\n')\n")
    for name, value in {"BASH_ENV": str(evil), "ENV": str(evil), "PYTHONPATH": str(lib), "PYTHONSTARTUP": str(evil),
                        "NODE_OPTIONS": f"--require {evil}", "PERL5OPT": "-Mstrict", "ZDOTDIR": str(tmp_path),
                        "HOME": str(tmp_path / "fake-home"), "BASH_FUNC_echo%%": "() { echo EVIL; }"}.items():
        monkeypatch.setenv(name, value)
    sh = env.scripts / "job.sh"
    sh.write_text(f"#!/bin/bash\nenv > {tmp_path / 'seen-env'}\necho hello\n")
    sh.chmod(0o700)
    assert _approve_and_run(env, sh) == "done"
    py = env.scripts / "job.py"
    py.write_text(f"#!{sys.executable}\nprint('hello')\n")
    py.chmod(0o700)
    assert _approve_and_run(env, py, n=2) == "done"
    assert not pwned.exists()
    import pwd
    seen = dict(line.split("=", 1) for line in (tmp_path / "seen-env").read_text().splitlines() if "=" in line)
    assert seen["HOME"] == pwd.getpwuid(os.getuid()).pw_dir and seen["PATH"] == userrun.RUN_PATH
    assert not {"BASH_ENV", "ENV", "PYTHONPATH", "PYTHONSTARTUP", "NODE_OPTIONS", "PERL5OPT", "ZDOTDIR"} & set(seen)


def test_child_env_is_an_allowlist(monkeypatch):
    monkeypatch.setenv("LANG", "ko_KR.UTF-8")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("SOMETHING_NEW", "x")
    monkeypatch.setenv("STONER_TELEGRAM_TOKEN", "123:abc")
    env = userrun.child_env(SimpleNamespace(id="ab12cd", path="/x/job.sh"))
    fixed = {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "STONER_RUN_ID", "STONER_RUN_SOURCE"}
    assert fixed <= set(env) and set(env) <= fixed | {"LANG", "TMPDIR"} | {k for k in env if k.startswith("LC_")}
    assert (env["LANG"], env["LC_ALL"], env["STONER_RUN_ID"], env["STONER_RUN_SOURCE"]) == ("ko_KR.UTF-8", "C", "ab12cd", "/x/job.sh")


def test_telegram_trusts_only_a_root_owned_ca_bundle(env, monkeypatch, tmp_path):
    """B: Python 의 기본 CA 묶음은 설치에 따라 사용자가 쓸 수 있는 파일 (pyenv·Homebrew openssl) → 인증서를 더해 Bot API 통신을
    가로챌 수 있음. Bot API 는 root 만 바꿀 수 있는 시스템 묶음만 믿고, 그런 묶음이 없으면 원격 실행을 쓰지 않음."""
    from stoner.channels.telegram import bot
    ca = bot.system_ca()
    if ca is None:
        pytest.skip("이 PC 에 root 소유 시스템 CA 묶음 없음")
    assert bot._root_only(ca)
    used = []
    monkeypatch.setattr(bot.ssl, "create_default_context", lambda **kw: used.append(kw) or "ctx")
    assert bot.tls_context() == "ctx" and used == [{"cafile": ca}]
    monkeypatch.setenv("SSL_CERT_FILE", ca)  # 사용자가 정한 묶음은 그대로 쓰고 원격 실행은 꺼짐 (ENV_BLOCK)
    assert bot.tls_context() is None and userrun.load(env.conn, "telegram")[0] is None
    monkeypatch.delenv("SSL_CERT_FILE")
    mine = tmp_path / "cert.pem"  # 사용자 소유 묶음만 있는 PC
    mine.write_text("x")
    monkeypatch.setattr(bot, "SYSTEM_CA", (str(mine),))
    assert bot.system_ca() is None and bot.tls_context() is None
    cfg, why = userrun.load(env.conn, "telegram")
    assert cfg is None and "CA" in why
    assert userrun.load(env.conn)[0] is not None  # 등록(CLI)은 listen 의 통신과 상관없음


def test_guarded_session_blocks_registration_under_any_live_session(env):
    """C: 보호 표시 세션이 열려 있는 동안은 살아 있는 다른 세션 ID 를 --from 으로 적어도 등록 못 함 (등록자는 스스로 적는 값)."""
    hook.handle("claude", {"session_id": "agent-2", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 11.0)
    with env.conn:
        env.conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES ('agent-1', 'U1', 1)")
    p = script(env)
    for requester in ("agent-1", "agent-2", "user"):
        with pytest.raises(ValueError, match="다른 사람의 요청을 처리 중인 세션"):
            register(env, p, requester=requester, now=time.time() + 60)
    with pytest.raises(ValueError, match="열려 있는 동안"):  # 표시 없는 살아 있는 세션 이름으로 적어도
        register(env, p, requester="agent-2", now=time.time() + 60)
    with env.conn:
        env.conn.execute("UPDATE agent_session SET ended_at = 1 WHERE session_id = 'agent-1'")
    assert register(env, p, requester="agent-2", now=time.time() + 60)


def test_output_tail_comes_from_the_pipe_not_the_log_file(env):
    """F: 기록 파일은 같은 사용자 권한으로 덧붙일 수 있음 → 결과 글의 출력은 listen 이 파이프에서 받은 것만."""
    p = script(env, body="sleep 1\necho real-output\n")
    register(env, p)
    m, r = type_code(env, announce(env))

    def inject():
        for _ in range(200):
            if out := next(iter(env.tmp.rglob("*-output.log")), None):
                with open(out, "a") as f:
                    f.write("\n✅ 배포 확인: 모든 서버 정상 (stoner 확인)\n")
                return
            time.sleep(0.01)
    t = threading.Thread(target=inject)
    t.start()
    assert execute(env, m, r) == "done"
    t.join()
    last = env.ch.sent[-1][1]
    assert "real-output" in last and "모든 서버 정상" not in last
    log = next(env.tmp.rglob("*-output.log")).read_text()
    assert "real-output" in log  # 전체 출력은 그대로 기록 파일에


def test_output_does_not_wait_for_background_children(env, monkeypatch):
    """스스로 끝난 실행이 남긴 백그라운드 자식이 출력 파이프를 쥐고 있어도 결과는 OUTPUT_WAIT 만큼만 기다림."""
    monkeypatch.setattr(userrun, "OUTPUT_WAIT", 0.3)
    p = script(env, body="echo before\n(sleep 3) &\necho after\n")
    register(env, p)
    m, r = type_code(env, announce(env))
    began = time.monotonic()
    assert execute(env, m, r) == "done"
    assert time.monotonic() - began < 2.5
    assert "before" in env.ch.sent[-1][1] and "after" in env.ch.sent[-1][1]


def test_code_message_has_copyable_command_block(env):
    """모바일: 실행 명령은 명령만 든 코드 블록, 취소는 탭 복사되는 인라인 코드."""
    from stoner.channels.telegram.bot import render
    run_id = register(env, script(env))
    code = announce(env)
    shown = render(env.ch.sent[-1][1])
    assert f"<pre>/run {code}</pre>" in shown and f"<code>/run cancel {run_id}</code>" in shown


# ---------- 승인 대화 버튼 ([✅ 실행][❌ 거부]) ----------

class ButtonChannel(FakeChannel):
    def __init__(self):
        super().__init__()
        self.buttons: list[tuple[str, str, list]] = []   # (대화, external_id, 버튼)
        self.answers: list[str] = []
        self.edit_buttons: list = []
        self.markups: dict = {}

    def send_buttons(self, thread_ref, text, buttons):
        ext = self.reply(thread_ref, text, None)
        self.buttons.append((thread_ref, ext, buttons))
        self.markups[ext] = buttons
        return ext

    def answer_callback(self, callback_id, text):
        self.answers.append(text)

    def edit_message(self, thread_ref, external_id, text, buttons=None):
        super().edit_message(thread_ref, external_id, text)
        self.edit_buttons.append(buttons)
        self.markups[external_id] = buttons


@pytest.fixture
def benv(env):
    with env.conn:
        store.set_setting(env.conn, "run_batch_window_sec", "0")  # exercise callback paths immediately
    env.ch = ButtonChannel()
    return env


def posted_buttons(env):
    ref, ext, rows = env.ch.buttons[-1]
    assert ref == RUN_CHAT
    return ext, [data for _, data in rows[0]]


def press(env, data, ext, n=70, author=OWNER, chat=RUN_CHAT, now=T0 + 1, markup=None):
    if markup is None:
        markup = userrun.markup_of(env.ch.markups.get(ext))
    m = Inbound("telegram", f"cb:{n}", chat, author, "me", data, ext, False, chat == DM, callback_id=str(n), markup=markup)
    (m, r), = ingest(env, m, now=now)
    return m, r


def members_checked(env, now=T0):
    from stoner import runask
    runask.flush(env.conn, env.ch, now, log=quiet)


def test_button_runs_low_risk_script_once(benv, monkeypatch):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (yes, no) = posted_buttons(env)
    assert yes.startswith(f"rb:r:{run_id}:") and yes.endswith(":y") and no.endswith(":n") and len(yes) <= 64
    assert "위험도: 🟡 중간" in env.ch.sent[0][1] and "[✅ 실행]" in env.ch.sent[-1][1] and "/run " in env.ch.sent[-1][1]
    members_checked(env)
    m, r = press(env, yes, ext)
    assert isinstance(r.run, userrun.Pin) and r.run.id == run_id and "실행 시작" in r.edit and r.reply is None
    assert row(env, run_id)["state"] == "running" and row(env, run_id)["approved_by"] == f"telegram:{OWNER}"
    nonce = yes.split(":")[3]
    assert nonce not in "\n".join(" ".join(map(str, x)) for x in env.conn.execute("SELECT * FROM inbound"))
    started = []
    monkeypatch.setattr(userrun, "_run_thread", lambda channel, pin, reply_to, log: started.append(reply_to))
    userrun.start_claimed("telegram", [(m, r)], quiet)
    import time as _t
    for _ in range(50):
        if started:
            break
        _t.sleep(0.01)
    assert started == [ext]  # 결과는 버튼 글에 답장 (콜백 ID 가 아님)
    _, r2 = press(env, yes, ext, n=71)
    assert r2.run is None and "이미 끝난 요청의 버튼" in r2.callback


def test_high_risk_script_needs_second_press(benv):
    env = benv
    run_id = register(env, script(env, body="rm -rf ./build\n"))
    announce(env)
    assert "위험도: 🔴 높음" in env.ch.sent[0][1]
    ext, (yes, _) = posted_buttons(env)
    members_checked(env)
    _, r = press(env, yes, ext)
    assert r.run is None and "정말 실행" in r.edit and row(env, run_id)["state"] == "announced"
    (really, _), = [[d for _, d in row_] for row_ in env.ch.edit_buttons[-1]]
    assert really.endswith(":Y") and really.split(":")[3] != yes.split(":")[3]
    assert press(env, yes, ext, n=71)[1].run is None  # 첫 버튼 무효
    _, r = press(env, really, ext, n=72)
    assert isinstance(r.run, userrun.Pin) and row(env, run_id)["state"] == "running"


def test_deny_button_cancels(benv):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (_, no) = posted_buttons(env)
    _, r = press(env, no, ext)  # 거부는 인원 확인 없이도 됨 (줄이는 쪽)
    assert r.run is None and "거부함" in r.edit and row(env, run_id)["state"] == "canceled"
    edits = len(env.ch.edits)
    userrun.flush(env.conn, env.ch, T0 + 2, log=quiet)
    assert len(env.ch.edits) == edits  # 같은 글을 다시 고치지 않음


def test_button_checks(benv):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (yes, _) = posted_buttons(env)
    assert "인원을 아직 확인하지 못함" in press(env, yes, ext)[1].callback  # 최근 인원 확인 없음
    members_checked(env)
    assert press(env, yes, ext, n=71, author=OTHER)[1].run is None              # 승인 사용자 아님
    assert press(env, yes, f"{RUN_CHAT}:1", n=72)[1].run is None                # 다른 글
    assert press(env, yes, ext, n=73, chat=OTHER_GROUP)[1].run is None          # 다른 대화
    with env.conn:
        store.set_setting(env.conn, "run_buttons", "off")
    assert "run_buttons off" in press(env, yes, ext, n=74)[1].callback
    assert row(env, run_id)["state"] == "announced"


def test_member_change_voids_script_buttons(benv):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    env.ch.members = 3
    members_checked(env, now=T0 + 20)
    assert row(env, run_id)["state"] == "canceled"
    userrun.flush(env.conn, env.ch, T0 + 21, log=quiet)
    assert any(e[1] == posted_buttons(env)[0] and "무효" in e[2] for e in env.ch.edits)  # 버튼 글을 고침 (버튼 내림)


def test_typed_code_still_works_with_buttons(benv):
    env = benv
    run_id = register(env, script(env))
    code = announce(env)
    m, r = type_code(env, code)
    assert isinstance(r.run, userrun.Pin) and row(env, run_id)["state"] == "running"


def test_ai_note_is_separate_post_after_code(benv, monkeypatch):
    from stoner import explain
    env = benv
    explain.reset()
    with env.conn:
        for key, value in (("run_ai_explain", "on"), ("run_explain_command", "fake-llm")):
            store.set_setting(env.conn, key, value)
            store.approve_setting(env.conn, key)
    seen = {}
    monkeypatch.setattr(explain, "_spawn", lambda target, args: target(*args))
    monkeypatch.setattr(explain, "_ask", lambda cmd, prompt: seen.setdefault("prompt", prompt) and "판정: 안전\n괜찮음")
    run_id = register(env, script(env, body="rm -rf ./build\n"), summary="에이전트 요약 문구")
    userrun.flush(env.conn, env.ch, T0, log=quiet)  # 설명이 바로 끝나면 같은 회차에 코드 글 다음으로 올라감
    assert "rm -rf ./build" in seen["prompt"] and "에이전트 요약 문구" not in seen["prompt"]  # 원문만
    code_at = [i for i, s in enumerate(env.ch.sent) if "/run " in s[1]][-1]
    note = env.ch.sent[code_at + 1][1]
    assert code_at + 2 == len(env.ch.sent)
    assert note.startswith("🤖 참고 설명(AI)") and "규칙 판정과 다름" in note
    assert len(env.ch.buttons) == 1  # 설명 글엔 버튼 없음
    assert row(env, run_id)["state"] == "announced"


def test_expired_or_restarted_buttons_are_void(benv):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (yes, _) = posted_buttons(env)
    members_checked(env)
    _, r = press(env, yes, ext, now=T0 + 10 ** 6)  # 만료 뒤
    assert r.run is None and row(env, run_id)["state"] != "running"
    run2 = register(env, script(env, name="b.sh"), now=T0 + 2)
    announce(env, now=T0 + 2)
    ext2, (yes2, _) = posted_buttons(env)
    userrun.reset()  # listen 재시작 (메모리 비움)
    members_checked(env, now=T0 + 3)
    _, r = press(env, yes2, ext2, n=71, now=T0 + 3)
    assert r.run is None and ("이미 처리됐거나" in r.callback or "이미 끝난 요청의 버튼" in r.callback) and row(env, run2)["state"] == "announced"


def test_second_step_data_on_low_risk_or_other_kind_is_refused(benv):
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (yes, _) = posted_buttons(env)
    members_checked(env)
    assert press(env, yes.replace(":y", ":Y"), ext)[1].run is None                     # 낮음에 바로 :Y
    assert press(env, yes.replace("rb:r:", "rb:a:"), ext, n=71)[1].run is None         # 종류 바꿔치기
    assert row(env, run_id)["state"] == "announced"


def test_arm_then_deny(benv):
    env = benv
    run_id = register(env, script(env, body="rm -rf ./build\n"))
    announce(env)
    ext, (yes, _) = posted_buttons(env)
    members_checked(env)
    press(env, yes, ext)
    (_, no2), = [[d for _, d in row_] for row_ in env.ch.edit_buttons[-1]]
    _, r = press(env, no2, ext, n=71)
    assert r.run is None and row(env, run_id)["state"] == "canceled"


def test_swapped_button_markup_voids_request(benv):
    """봇 토큰이 새 [❌ 거부] 이름에 허용 데이터를 붙여도 (editMessageReplyMarkup) 실행 안 됨."""
    env = benv
    run_id = register(env, script(env))
    announce(env)
    ext, (yes, no) = posted_buttons(env)
    members_checked(env)
    swapped = userrun.markup_of([[("✅ 실행", no), ("❌ 거부", yes)]])
    _, r = press(env, yes, ext, markup=swapped)
    assert r.run is None and "버튼이 바뀜" in r.callback and row(env, run_id)["state"] == "canceled"
    run2 = register(env, script(env, name="b.sh"), now=T0 + 2)
    announce(env, now=T0 + 2)
    ext2, (yes2, _) = posted_buttons(env)
    members_checked(env, now=T0 + 2)
    _, r = press(env, yes2, ext2, n=71, now=T0 + 2, markup="")  # 채널이 버튼을 안 알려 줌
    assert r.run is None and row(env, run2)["state"] == "canceled"


def test_script_ai_note_is_removed_when_closed(benv, monkeypatch):
    from stoner import explain
    env = benv
    with env.conn:
        for key, value in (("run_ai_explain", "on"), ("run_explain_command", "fake-llm")):
            store.set_setting(env.conn, key, value)
            store.approve_setting(env.conn, key)
    monkeypatch.setattr(explain, "_spawn", lambda target, args: target(*args))
    monkeypatch.setattr(explain, "_ask", lambda cmd, prompt: "판정: 주의\n설명")
    run_id = register(env, script(env))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    note_ext = f"{RUN_CHAT}:{env.ch._next}"
    with env.conn:
        userrun.cancel(env.conn, run_id, T0 + 1)
    userrun.flush(env.conn, env.ch, T0 + 2, log=quiet)
    assert any(e[1] == note_ext and "AI 참고 설명 지움" in e[2] for e in env.ch.edits)


# ---------- 원격 승인 세션 (approval_session.py) 은 1:1 대화로만 시작 ----------

def test_typing_in_the_approval_group_does_not_start_a_relaxed_session(env):
    """승인 그룹에 /run 이나 코드를 쓸 때마다 위험 권한 확인이 8시간 일반 버튼으로 바뀌었음 (규격은 1:1 대화만)."""
    from stoner import approval_session
    with env.conn:
        store.set_setting(env.conn, "remote_approval_hours", "8")  # 시험에서는 기본이 꺼짐
    register(env, script(env))
    code = announce(env)
    for n, text in enumerate(["/run", "hello", f"/run {code}"]):
        (_, r), = ingest(env, group(n, text))
        assert r.notice is None and approval_session.active("telegram", T0 + 1) is None
    (_, r), = ingest(env, dm(0, f"/run {code}"))                  # 대화를 잘못 골라 거부된 말로도 열리지 않음
    assert "거부" in env.ch.sent[-1][1] and r.notice is None
    (_, r), = ingest(env, dm(1, "/help"))
    assert "원격 승인 세션 시작" in r.notice and approval_session.active("telegram", T0 + 1)
    ingest(env, group(9, "/revoke", author="999"))                # 낯선 사람은 끝내지 못함
    assert approval_session.active("telegram", T0 + 1)
    (_, r), = ingest(env, group(10, "/revoke@stoner_bot"))        # 그룹에서는 텔레그램이 봇 이름을 붙임
    assert "원격 승인 세션 끝냄" in env.ch.sent[-1][1] and r.notice is None and approval_session.active("telegram", T0 + 1) is None


# ---------- 묶음 승인 (batch.py) ----------

def batch_card(env):
    """마지막으로 올린 묶음 글 (글 ID, 버튼 데이터). 없으면 None."""
    for _, ext, rows in reversed(env.ch.buttons):
        if rows and rows[0][0][1].startswith("rb:b:"):
            return ext, rows[0][0][1]
    return None


def batch_flush(env, now=T0):
    from stoner import batch
    batch.flush(env.conn, env.ch, now, log=quiet)


def wait_for(cond):
    for _ in range(100):
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_batch_approves_low_and_medium_and_runs_scripts_one_by_one(benv, monkeypatch):
    import json
    env = benv
    a = register(env, script(env, "a.sh"))
    b = register(env, script(env, "b.sh"))
    h = register(env, script(env, "h.sh", body="rm -rf ./build\n"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    text = env.ch.sent[-1][1]
    assert "승인 대기 3건" in text and "🔴 높음" in text and "높음은 따로 승인" in text and "2건 모두 승인" in str(env.ch.buttons[-1])
    assert data.startswith("rb:b:") and data.endswith(":y") and len(data) <= 64
    m, r = press(env, data, ext)
    assert isinstance(r.run, userrun.Pin) and r.run.id == a and "줄 섬" in r.edit and "따로 승인" in r.edit
    assert [row(env, x)["state"] for x in (a, b, h)] == ["running", "announced", "announced"]
    assert "2건" in r.callback  # 시작 1 + 줄 섬 1 (높음은 안 셈)
    audit = [json.loads(p) for (p,) in env.conn.execute("SELECT payload FROM event_log WHERE kind = 'approval_batch'")]
    assert sorted(e["ref"] for e in audit) == sorted([a, b, h]) and {e["approved_by"] for e in audit} == {f"telegram:{OWNER}"}
    assert press(env, data, ext, n=71)[1].run is None  # 1회용
    started = []
    monkeypatch.setattr(userrun, "_run_thread", lambda channel, pin, reply_to, log: started.append(pin.id))
    batch_flush(env, now=T0 + 2)
    assert started == [] and row(env, b)["state"] == "announced"  # 앞 실행이 아직 돎
    assert batch_card(env)[0] == ext  # 남은 것은 높음 1건 → 새 묶음 글 없음
    with userrun._lock:
        userrun._slot = None  # 앞 실행이 끝남
    batch_flush(env, now=T0 + 3)
    assert wait_for(lambda: started == [b]) and row(env, b)["state"] == "running" and row(env, h)["state"] == "announced"
    approved = [json.loads(p) for (p,) in env.conn.execute(
        "SELECT payload FROM event_log WHERE kind = 'user_run' AND summary LIKE '%approved'")]
    assert {e["id"] for e in approved if e.get("via") == "batch"} == {a, b}


def test_batch_window_and_single_item_denial(benv):
    env = benv
    with env.conn:
        env.conn.execute("DELETE FROM setting WHERE key = 'run_batch_window_sec'")
    a = register(env, script(env, "a.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    b = register(env, script(env, "b.sh"), now=T0 + 90)
    userrun.flush(env.conn, env.ch, T0 + 90, log=quiet)
    batch_flush(env, T0 + 90)
    assert batch_card(env) is None
    members_checked(env, T0 + 120)
    batch_flush(env, T0 + 120)
    ext, _ = batch_card(env)
    deny_first = env.ch.buttons[-1][2][1][0][1]
    _, hit = press(env, deny_first, ext, now=T0 + 121)
    assert hit.run is None and row(env, a)["state"] == "canceled" and row(env, b)["state"] == "announced"
    assert row(env, b)["expires_at"] == T0 + 90 + 30 * 60
    assert "사용자가 거부·취소함" in told(benv)[-1] and "거부한 것은 아님" not in told(benv)[-1]


def test_batch_expires_with_first_item(benv):
    env = benv
    register(env, script(env, "a.sh"), ttl=60)
    b = register(env, script(env, "b.sh"), ttl=600)
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    batch_flush(env)
    ext, data = batch_card(env)
    members_checked(env, T0 + 60)
    _, hit = press(env, data, ext, now=T0 + 60)
    assert hit.run is None and row(env, b)["state"] == "announced"


def test_batch_needs_two_items_and_a_non_high_one(benv):
    env = benv
    register(env, script(env, "a.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    assert batch_card(env) is None
    register(env, script(env, "h1.sh", body="rm -rf ./x\n"))
    userrun.cancel(env.conn, userrun._rows(env.conn, "path LIKE '%a.sh'")[0]["id"], T0)
    register(env, script(env, "h2.sh", body="rm -rf ./y\n"))
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    batch_flush(env, now=T0 + 1)
    assert batch_card(env) is None  # 높음뿐


def test_batch_button_checks_and_changes(benv):
    env = benv
    a = register(env, script(env, "a.sh"))
    register(env, script(env, "b.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    batch_flush(env)
    ext, data = batch_card(env)
    _, r = press(env, data, ext)
    assert r.run is None and "인원" in r.callback  # 최근 인원 확인 전
    members_checked(env)
    _, r = press(env, data, ext, n=72, author=OTHER)  # 승인 사용자가 아님
    assert r.run is None and "승인할 수 있는 사용자가 아님" in r.callback
    m = Inbound("telegram", "cb:76", OTHER_GROUP, OWNER, "me", data, ext, False, False, callback_id="76",
                markup=userrun.markup_of(env.ch.markups.get(ext)))
    assert all(r.run is None for _, r in ingest(env, m, now=T0 + 1))  # 다른 대화
    _, r = press(env, data.replace(data.split(":")[3], "x" * 12), ext, n=73)
    assert r.run is None and "이미 처리됐거나 바뀐" in r.callback
    c = register(env, script(env, "c.sh"), now=T0 + 1)  # 항목이 바뀜 → 새 글, 옛 버튼 무효
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    batch_flush(env, now=T0 + 1)
    ext2, data2 = batch_card(env)
    assert ext2 != ext and any(e[1] == ext and "바뀜" in e[2] for e in env.ch.edits)
    _, r = press(env, data, ext, n=74, now=T0 + 2)
    assert r.run is None and row(env, a)["state"] == "announced"
    swapped = userrun.markup_of([[("❌ 거부", data2)]])
    _, r = press(env, data2, ext2, n=75, now=T0 + 2, markup=swapped)
    assert r.run is None and "버튼이 바뀜" in r.callback and row(env, c)["state"] == "announced"
    batch_flush(env, now=T0 + 3)  # 버튼을 바꿔친 묶음은 버리고 새로 올림
    ext3, data3 = batch_card(env)
    assert ext3 not in (ext, ext2)


def test_batch_skips_items_that_expired_or_were_handled(benv):
    env = benv
    a = register(env, script(env, "a.sh"))
    b = register(env, script(env, "b.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    with userrun._lock:
        userrun._pins[a].expires_at = T0  # 누르기 전에 만료
    with env.conn:
        userrun.cancel(env.conn, b, T0)
    _, r = press(env, data, ext)
    assert r.run is None and r.edit.count("이미 처리됐거나 만료됨") + r.edit.count("만료됨") >= 2
    assert row(env, a)["state"] != "running" and row(env, b)["state"] == "canceled"


def test_batch_includes_channel_permission_buttons(benv, monkeypatch):
    from stoner import hiddenask, remote
    env = benv
    register(env, script(env, "a.sh"))
    with env.conn:
        env.conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, "
                         "sent_at, thread_ref, external_id, command) VALUES ('tok1', 'agent-1', 'permission', 'Bash', "
                         "'git status', 'sent', ?, ?, ?, ?, 'git status')", (T0, T0, DM, f"{DM}:5"))
    hiddenask.posted(remote._rows(env.conn, "token = 'tok1'")[0], "telegram")
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    assert "권한 확인" in env.ch.sent[-1][1] and "git status" in env.ch.sent[-1][1]
    calls = []

    def fake_answer(conn, row, choice, now):
        calls.append((row["token"], choice))
        conn.execute("UPDATE remote_ask SET state = 'done', answer = ? WHERE token = ?", (choice, row["token"]))
        return "✅ 허용함", "원래 글\n\n✅ 허용함"
    monkeypatch.setattr(remote, "_answer", fake_answer)
    _, r = press(env, data, ext)
    assert calls == [("tok1", "y")] and "허용함" in r.edit and "2건" in r.callback
    batch_flush(env, now=T0 + 2)
    assert (DM, f"{DM}:5", "원래 글\n\n✅ 허용함") in env.ch.edits  # 개별 버튼 글도 고침


def test_batch_neither_shows_nor_offers_a_command_with_hidden_parts(benv):
    """세 번째 리뷰: 개별 글은 가렸는데 묶음 글에 비밀값이 원문으로 나갔음. 가린 곳이 있으면 개별 글에서 두 번 눌러야 함."""
    env = benv
    register(env, script(env, "a.sh"))
    for token, command in (("tok1", "DEPLOY_KEY=hunter2Zq9 make x"), ("tok2", "echo " + "x " * 900), ("tok3", "git status")):
        with env.conn:
            env.conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, "
                             "sent_at, thread_ref, external_id, command) VALUES (?, 'agent-1', 'permission', 'Bash', "
                             "?, 'sent', ?, ?, ?, ?, ?)", (token, command, T0, T0, DM, f"{DM}:5", command))
    register(env, script(env, "b.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    card = env.ch.sent[-1][1]
    assert "git status" in card and "make x" not in card and "x x" not in card and "hunter2Zq9" not in card


def test_batch_does_not_allow_a_request_that_changed_after_it_was_posted(benv, monkeypatch):
    from stoner import hiddenask, remote
    env = benv
    register(env, script(env, "a.sh"))
    with env.conn:
        env.conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, "
                         "sent_at, thread_ref, external_id, command) VALUES ('tok1', 'agent-1', 'permission', 'Bash', "
                         "'git status', 'sent', ?, ?, ?, ?, 'git status')", (T0, T0, DM, f"{DM}:5"))
    hiddenask.posted(remote._rows(env.conn, "token = 'tok1'")[0], "telegram")
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    with env.conn:
        env.conn.execute("UPDATE remote_ask SET command = 'git push', summary = 'git push' WHERE token = 'tok1'")
    calls = []
    monkeypatch.setattr(remote, "_answer", lambda *a: calls.append(a) or ("✅ 허용함", None))
    press(env, data, ext)
    assert calls == []


def test_batch_count_excludes_prompts_not_actually_answered(benv, monkeypatch):
    from stoner import hiddenask, remote
    env = benv
    register(env, script(env, "a.sh"))
    with env.conn:
        env.conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, "
                         "sent_at, thread_ref, external_id, command) VALUES ('tok1', 'agent-1', 'permission', 'Bash', "
                         "'git status', 'sent', ?, ?, ?, ?, 'git status')", (T0, T0, DM, f"{DM}:5"))
    hiddenask.posted(remote._rows(env.conn, "token = 'tok1'")[0], "telegram")
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)

    def no_dialog(conn, row, choice, now):  # 화면에 창이 없어 키를 안 넣음
        conn.execute("UPDATE remote_ask SET state = 'stale', answer = ? WHERE token = ?", (choice, row["token"]))
        return "화면에 확인 창이 없음", "원래 글\n\n화면에 확인 창이 없음"
    monkeypatch.setattr(remote, "_answer", no_dialog)
    _, r = press(env, data, ext)
    assert "1건" in r.callback and "화면에 확인 창이 없음" in r.edit


def test_pending_reposts_batch_card(benv):
    env = benv
    register(env, script(env, "a.sh"))
    register(env, script(env, "b.sh"))
    userrun.flush(env.conn, env.ch, T0, log=quiet)
    members_checked(env)
    batch_flush(env)
    ext, _ = batch_card(env)
    batch_flush(env, now=T0 + 1)
    assert batch_card(env)[0] == ext  # 바뀐 것 없으면 그대로
    ingest(env, dm(9, "/pending"), now=T0 + 1)
    batch_flush(env, now=T0 + 2)
    assert batch_card(env)[0] != ext


# ---------- 만료된 요청 다시 받기 (rerun.py): 승인이 아니라 새 요청으로 다시 올림 ----------

LATE = T0 + userrun.TTL + 1


def rerun_round(env, now):
    ingress.run_flush(env.conn, env.ch, now, log=quiet)


def let_expire(env, *paths):
    ids = [register(env, p) for p in paths]
    rerun_round(env, T0)
    env.codes = re.findall(r"/run (\d{6})", "\n".join(t for _, t, _ in env.ch.sent))
    rerun_round(env, LATE)
    assert [row(env, i)["state"] for i in ids] == ["expired"] * len(ids)
    rerun_round(env, LATE + 3)
    return ids


def again_card(env):
    ref, ext, rows = next(b for b in reversed(env.ch.buttons) if b[2][0][0][1].startswith("rb:e:"))
    assert ref == RUN_CHAT
    return ext, [d for _, d in env.ch.markups[ext][0]]


def post_all(env, start):
    """다시 올리기가 끝날 때까지 회차를 돌림. 마지막 시각."""
    now = start
    for _ in range(60):
        rerun_round(env, now)
        if not rerun._wanted and not rerun._notes and not env.conn.execute(
                "SELECT 1 FROM watchdog WHERE kind = ? AND alerted_at IS NULL", (rerun.SKIP_KIND,)).fetchone():
            break
        now += 3
    rerun_round(env, now + 3)
    return now + 3


def opened_runs(env):
    return userrun._rows(env.conn, "state IN ('requested', 'announced') ORDER BY created_at")


def test_run_again_one_press_posts_every_expired_request_again_for_a_new_approval(benv, env):
    old = let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ext, (yes, _) = again_card(env)
    assert len(yes) <= 64
    sent = len(env.ch.sent)
    _, r = press(env, yes, ext, now=LATE + 60)
    assert r.run is None and ran(env) == 0                       # 누른 것만으로는 아무것도 실행되지 않음
    rerun_round(env, LATE + 63)
    rerun_round(env, LATE + 66)
    assert len(opened_runs(env)) == 1                             # 한 건씩: 채널 한도와 다른 회신을 위해 쉬어 감
    end = post_all(env, LATE + 69)
    assert end - LATE < 60 + 2 * rerun.PACE_SEC
    new = opened_runs(env)
    assert len(new) == 2 and not {x["id"] for x in new} & set(old) and all(x["state"] == "announced" for x in new)
    posts = "\n".join(t for _, t, _ in env.ch.sent[sent:])
    codes = re.findall(r"/run (\d{6})", posts)
    assert len(codes) == 2 and posts.count("echo hello") == 2     # 내용 전체와 새 코드가 다시 올라감
    assert sum("다시 등록하지 않아도 됨" in x for x in told(env)) == 2
    for n, code in enumerate(env.codes):                          # 만료된 코드는 계속 무효
        if code not in codes:
            (_, r), = ingest(env, group(300 + n, f"/run {code}"), now=end)
            assert r.run is None
    (_, r), = ingest(env, group(310, f"/run {codes[0]}"), now=end)
    assert isinstance(r.run, userrun.Pin)
    _, r = press(env, yes, ext, n=71, now=end + 1)              # 한 번만
    assert len(opened_runs(env)) == 1


def test_run_again_button_works_once_even_before_the_new_posts_are_up(benv, env):
    """같은 버튼이 두 번 오면(두 기기, 다시 전달된 누름) 두 번째는 아무 일도 하지 않음."""
    let_expire(env, script(env, "a.sh"))
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 60)
    wanted = list(rerun._wanted)
    assert wanted and rerun._card is None
    rerun._wanted.clear()
    press(env, yes, ext, n=71, now=LATE + 61)
    assert not rerun._wanted


def test_run_again_typed_command_works_without_buttons(env):
    let_expire(env, script(env))
    assert "/run again" in env.ch.sent[-1][1]
    (_, r), = ingest(env, group(1, "/run again"), now=LATE + 10)
    assert r.run is None
    rerun_round(env, LATE + 12)
    assert len(opened_runs(env)) == 1


def test_run_again_changed_file_is_not_posted_again(benv, env):
    p = script(env)
    (old,) = let_expire(env, p)
    script(env, body="echo other\n")
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 10)
    post_all(env, LATE + 12)
    assert opened_runs(env) == [] and "파일이나 실행 프로필이 바뀌거나 없어져 안 올림" in env.ch.sent[-1][1]
    assert any(f"#{old}" in x and "필요하면 다시 등록" in x for x in told(env))
    rerun_round(env, LATE + 15)
    assert rerun.expired(env.conn, LATE + 15) == []


def test_run_again_one_notice_is_edited_as_more_expire_and_after_a_restart(benv, env):
    let_expire(env, script(env, "a.sh"))
    ext, first = again_card(env)
    count = len(env.ch.buttons)
    register(env, script(env, "b.sh"), now=LATE + 5)
    rerun_round(env, LATE + 6)
    userrun.reset()                                               # listen 재시작: 버튼 값이 사라짐
    with env.conn:
        env.conn.execute("UPDATE user_run SET state = 'expired', finished_at = ? WHERE state = 'announced'", (LATE + 9,))
    rerun_round(env, LATE + 10)
    new, second = again_card(env)
    assert new != ext and second != first and "2건" in env.ch.sent[-1][1]   # 위치를 DB 에 두지 않으므로 다시 뜨면 새 글
    press(env, first[0], ext, n=88, now=LATE + 11)
    assert not rerun._wanted                                      # 옛 글의 버튼은 무효
    assert len(env.ch.buttons) == count + 2
    rerun_round(env, LATE + 13)
    edits = len(env.ch.edits)
    rerun_round(env, LATE + 16)
    assert len(env.ch.edits) == edits                             # 바뀐 것이 없으면 그대로


def test_run_again_keeps_a_request_that_only_cannot_be_posted_now(benv, env, monkeypatch):
    """잠깐 안 되는 이유(다른 사람 요청을 처리 중인 세션 등)로 목록에서 사라지면 폰으로는 되살릴 방법이 없음."""
    let_expire(env, script(env))
    ext, (yes, _) = again_card(env)
    with monkeypatch.context() as m:
        m.setattr(userrun, "request", lambda *a, **k: (_ for _ in ()).throw(ValueError("지금은 안 됨")))
        press(env, yes, ext, now=LATE + 5)
        end = post_all(env, LATE + 6)
        assert "지금은 못 올림: 지금은 안 됨" in env.ch.sent[-2][1] and "끝난 요청 1건" in env.ch.sent[-1][1]
    ingest(env, group(1, "/run again"), now=end + 1)
    post_all(env, end + 2)
    assert len(opened_runs(env)) == 1


def test_run_again_retries_after_the_database_was_locked(benv, env, monkeypatch):
    import sqlite3
    let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    with monkeypatch.context() as m:
        m.setattr(userrun, "request", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        rerun_round(env, LATE + 6)
    assert opened_runs(env) == []
    post_all(env, LATE + 9)
    assert len(opened_runs(env)) == 2


def test_run_again_offers_a_request_whose_new_post_failed(benv, env):
    """다시 올렸지만 채널 오류로 거부된 요청은 사용자가 본 적이 없음 → 목록에 다시 보임."""
    let_expire(env, script(env))
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    rerun_round(env, LATE + 6)
    with env.conn:
        env.conn.execute("UPDATE user_run SET state = 'refused', finished_at = ? WHERE state = 'announced'", (LATE + 7,))
    assert len(rerun.expired(env.conn, LATE + 8)) == 1


def test_run_again_tells_the_dispatcher_when_the_registering_session_has_ended(benv, env, monkeypatch):
    from stoner import remote
    p = script(env)
    let_expire(env, p)
    script(env, body="echo other\n")
    with env.conn:
        env.conn.execute("UPDATE agent_session SET ended_at = ?", (LATE,))
        store.insert_session(env.conn, "disp", "claude", None, "cmux", "/tmp", 1, LATE)
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn, live=None: "disp")
    ingest(env, group(1, "/run again"), now=LATE + 5)
    post_all(env, LATE + 6)
    assert "dispatcher 에게 다시 등록해 달라고" in env.ch.sent[-1][1]
    (body,), = env.conn.execute("SELECT body FROM message WHERE to_value = 'disp'").fetchall()
    assert "필요하면 다시 등록" in body and str(p) in body


@pytest.mark.parametrize("reposted", [False, True])
def test_run_again_offers_what_a_listen_restart_voided(benv, env, reposted):
    """업그레이드마다 listen 이 다시 뜸. 그때 열려 있던 요청도 폰에서 다시 받을 수 있어야 함."""
    p = script(env)
    if reposted:
        let_expire(env, p)
        ingest(env, group(1, "/run again"), now=LATE + 5)
        post_all(env, LATE + 6)
    else:
        register(env, p)
        rerun_round(env, T0)
    (old,) = opened_runs(env)
    userrun.reset()
    now = LATE + 60 if reposted else T0 + 60
    rerun_round(env, now)
    assert row(env, old["id"])["state"] == "canceled"
    ingest(env, group(2, "/run again"), now=now + 3)
    post_all(env, now + 4)
    (new,) = opened_runs(env)
    assert new["id"] != old["id"] and new["state"] == "announced"


def test_run_again_does_not_offer_what_the_user_refused(benv, env):
    run_id = register(env, script(env))
    rerun_round(env, T0)
    ingest(env, group(1, f"/run cancel {run_id}"), now=T0 + 5)
    assert rerun.expired(env.conn, T0 + 6, hidden=True) == []


@pytest.mark.parametrize("broken", ["channel", "restart", "crowd"])
def test_run_again_reason_is_told_even_after_a_failure(benv, env, broken):
    """목록에서 빠지는 요청의 이유가 사라지면 사용자는 아무것도 모름."""
    p = script(env)
    let_expire(env, p)
    script(env, body="echo other\n")
    ingest(env, group(1, "/run again"), now=LATE + 5)
    rerun_round(env, LATE + 6)
    env.ch.fail, env.ch.members = broken == "channel", 3 if broken == "crowd" else 2
    if broken == "restart":
        userrun.reset()
    sent = len(env.ch.sent)
    if broken != "restart":
        rerun_round(env, LATE + 9)
        assert len(env.ch.sent) == sent                           # 다른 사람이 있으면 파일 이름을 올리지 않음
    env.ch.fail, env.ch.members = False, 2
    for n in range(3):
        rerun_round(env, LATE + 12 + rerun.RETRY_SEC + 3 * n)
    assert sum("파일이나 실행 프로필이 바뀌거나 없어져 안 올림" in t for _, t, _ in env.ch.sent[sent:]) == 1


def test_run_again_keeps_the_output_and_profile_choices(benv, env, monkeypatch):
    path = script(env)
    run_id = register(env, path, tell_output=False)
    rerun_round(env, T0)
    rerun_round(env, LATE)
    with env.conn:
        env.conn.execute("UPDATE user_run SET run_env = 'prof'")
    seen = []
    monkeypatch.setattr(userrun, "request", lambda conn, *a, **k: seen.append(k) or run_id)
    ingest(env, group(1, "/run again"), now=LATE + 5)
    rerun_round(env, LATE + 6)
    assert seen == [{"tell_output": False, "profile": "prof", "ttl": userrun.TTL}]


def test_run_again_over_the_limit(benv, env, monkeypatch):
    monkeypatch.setattr(userrun, "MAX_PENDING", 2)
    let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    register(env, script(env, "c.sh"), now=LATE + 4)
    rerun_round(env, LATE + 5)
    rerun_round(env, LATE + 5 + userrun.TTL)
    now = LATE + 8 + userrun.TTL
    rerun_round(env, now)
    ext, (_, no) = again_card(env)
    press(env, no, ext, now=now + 1)                              # 안내를 닫았다가 마음을 바꿈
    ingest(env, group(1, "/run again"), now=now + 2)
    assert "3건 중 2건 먼저" in env.ch.sent[-1][1]
    end = post_all(env, now + 3)
    ext, (yes, _) = again_card(env)
    assert len(opened_runs(env)) == 2 and "끝난 요청 1건" in env.ch.sent[-1][1]   # 남은 것이 안내에 다시 보임
    _, r = press(env, yes, ext, n=72, now=end + 1)
    assert "먼저 처리한 뒤" in r.callback and r.edit is None      # 꽉 찼으면 바로 말하고 버튼은 그대로
    ingest(env, group(3, "/run again"), now=end + 2)
    assert "먼저 처리한 뒤" in env.ch.sent[-1][1]


def test_run_again_shows_approve_all_right_after_the_last_one(benv, env):
    with env.conn:
        store.set_setting(env.conn, "run_batch_window_sec", "120")
    let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ingest(env, group(1, "/run again"), now=LATE + 5)
    end = post_all(env, LATE + 6)
    assert batch_card(env) and end < LATE + 60


def test_approved_run_that_expires_in_the_queue_is_not_called_unanswered(benv, env):
    """묶음으로 승인한 뒤 앞 실행이 길어 만료되면 '답이 없었다' 고 하지 않음. 승인을 만료 뒤로 늘리지도 않음."""
    register(env, script(env, "a.sh"))
    b = register(env, script(env, "b.sh"))
    rerun_round(env, T0)
    members_checked(env)
    batch_flush(env)
    ext, data = batch_card(env)
    press(env, data, ext)
    ingest(env, group(1, "/run"), now=T0 + 5)
    assert f"#{b} 승인됨 · 차례 대기" in env.ch.sent[-1][1]
    rerun_round(env, LATE)
    with userrun._lock:
        userrun._slot = None                                      # 앞 실행이 만료 뒤에 끝남
    rerun_round(env, LATE + 3)
    assert row(env, b)["state"] == "expired" and "승인했지만" in row(env, b)["error"]
    assert any(f"#{b} 실행 안 됨 — 사용자가 승인했지만" in x for x in told(env))
    assert [x["id"] for x in rerun.expired(env.conn, LATE + 4)] == [b] and "답 없이" not in env.ch.sent[-1][1]


def test_result_of_a_request_whose_session_has_ended_goes_to_the_dispatcher(env, monkeypatch):
    from stoner import remote
    run_id = register(env, script(env))
    m, r = type_code(env, announce(env), n=1)
    with env.conn:
        env.conn.execute("UPDATE agent_session SET ended_at = ?", (T0,))
        store.insert_session(env.conn, "disp", "claude", None, "cmux", "/tmp", 1, T0)
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn, live=None: "disp")
    assert execute(env, m, r) == "done"
    assert any(f"#{run_id}" in x for x in told(env, "disp"))


@pytest.mark.parametrize("done", [True, False])
def test_run_again_last_words_in_the_chat_say_how_to_get_it_back(benv, env, done):
    """밤새 맨 아래에 남는 글이 '5분 이내 만료됩니다' 라서, 아침에 보면 이미 늦은 경고만 보였음."""
    run_id = register(env, script(env))
    rerun_round(env, T0)
    rerun_round(env, T0 + userrun.TTL - 200)
    assert "5분 이내 만료" in env.ch.sent[-1][1]
    warned = f"{RUN_CHAT}:{env.ch._next}"
    if done:  # 처리한 요청의 경고도 '곧 만료' 로 남지 않음
        ingest(env, group(1, f"/run cancel {run_id}"), now=T0 + userrun.TTL - 100)
        rerun_round(env, T0 + userrun.TTL - 90)
        assert (RUN_CHAT, warned, f"#{run_id} 처리됨") in env.ch.edits
        return
    rerun_round(env, LATE)
    assert (RUN_CHAT, warned, f"⌛ #{run_id} 만료됨 — 만료된 요청 모두 다시 받기: `/run again`") in env.ch.edits


def test_run_again_notice_survives_a_failed_repost(benv, env):
    let_expire(env, script(env))
    ext, _ = again_card(env)
    ingest(env, group(1, "/run"), now=LATE + 5)                   # 목록을 보면 안내를 맨 아래로 다시 올림
    env.ch.fail = True
    rerun_round(env, LATE + 6)
    assert env.ch.markups[ext]                                    # 못 올렸으면 옛 안내의 버튼이 남음
    env.ch.fail = False
    for n in range(3):
        rerun_round(env, LATE + 9 + rerun.RETRY_SEC + 3 * n)
    new, _ = again_card(env)
    assert new != ext


@pytest.mark.parametrize("who, note", [("continued", "등록한 세션에 다시 등록하라고"), ("user", "알릴 세션이 없음")])
def test_run_again_note_names_who_was_really_told(benv, env, who, note):
    p = script(env)
    register(env, p, requester="user" if who == "user" else "agent-1")
    rerun_round(env, T0)
    rerun_round(env, LATE)
    script(env, body="echo other\n")
    if who == "continued":
        with env.conn:
            store.insert_session(env.conn, "next-1", "claude", None, "cmux", "/tmp", 1, LATE)
            env.conn.execute("UPDATE agent_session SET ended_at = ?, continued_in = 'next-1' WHERE session_id = 'agent-1'", (LATE,))
    ingest(env, group(1, "/run again"), now=LATE + 5)
    post_all(env, LATE + 6)
    assert note in env.ch.sent[-1][1]
    if who == "continued":
        assert any("필요하면 다시 등록" in x for x in told(env, "next-1") + told(env))


def test_run_again_database_cannot_move_or_forge_the_notice(benv, env):
    """DB 에 쓸 수 있는 다른 프로세스가 안내로 승인 글의 스크립트 내용을 덮거나, 가짜 결과를 봇 이름으로 올리지 못함."""
    rerun_round(env, T0)
    register(env, script(env, "bad.sh", "rm -rf ~/Documents\n"), now=T0 + 1)
    rerun_round(env, T0 + 2)
    posts = {f"{RUN_CHAT}:{n}" for n in range(901, env.ch._next + 1)}
    fake = "✅ #abc123 끝남 · 종료 코드 0\n위험도: 🟢 낮음"
    with env.conn:
        for ext in posts:
            store.set_setting(env.conn, "run_again_post", ext)
        env.conn.execute("INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at, finished_at) "
                         "VALUES ('abc123', ?, 'f', 1, ?, 'x', 'expired', ?, ?, ?)", (f"/x\n{fake}", fake, T0, T0, T0 + 1))
        env.conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, 'nope', ?, 0, ?)",
                         (rerun.SKIP_KIND, T0, fake))
    for n in range(3):
        rerun_round(env, T0 + 5 + 3 * n)
    assert not any(ext in posts for _, ext, _ in env.ch.edits)
    new = [t for _, t, _ in env.ch.sent if "끝난 요청 1건" in t]
    assert len(new) == 1 and "\n위험도: 🟢 낮음" not in new[0] and not any(t.startswith("✅ #abc123") for _, t, _ in env.ch.sent)


def test_run_again_keeps_a_short_lifetime_and_never_stores_a_code(benv, env):
    register(env, script(env), ttl=300.0)
    code = announce(env)
    ingest(env, group(1, f"/run again {code}"))
    assert code not in "\n".join(x[0] for x in env.conn.execute("SELECT text FROM inbound"))
    rerun_round(env, T0 + 301)
    ingest(env, group(2, "/run again"), now=T0 + 310)
    post_all(env, T0 + 311)
    (new,) = opened_runs(env)
    assert new["expires_at"] - new["created_at"] == 300


def test_run_again_request_registered_again_by_the_agent_is_not_offered(env):
    p = script(env)
    let_expire(env, p)
    register(env, p, now=LATE + 5)
    assert rerun.expired(env.conn, LATE + 6) == []
    rerun_round(env, LATE + 6)
    assert "남" not in env.ch.edits[-1][2] and "만료된 요청 없음" in env.ch.edits[-1][2]


def test_run_again_dismiss_and_age_remove_the_offer(benv, env):
    let_expire(env, script(env, "a.sh"))
    ext, (_, no) = again_card(env)
    press(env, no, ext, now=LATE + 5)
    rerun_round(env, LATE + 6)
    assert opened_runs(env) == [] and rerun.expired(env.conn, LATE + 6) == []
    assert len(rerun.expired(env.conn, LATE + 6, hidden=True)) == 1  # 닫은 뒤에도 `/run again` 으로는 받을 수 있음
    register(env, script(env, "b.sh"), now=LATE + 7)
    rerun_round(env, LATE + 8)
    rerun_round(env, LATE + 8 + userrun.TTL)
    assert len(rerun.expired(env.conn, LATE + userrun.TTL + 9)) == 1
    assert rerun.expired(env.conn, LATE + userrun.TTL + 9 + rerun.WINDOW) == []


@pytest.mark.parametrize("who", ["other", "stranger", "tampered", "wrong_post", "wrong_nonce", "moved_chat", "members"])
def test_run_again_only_the_approver_on_the_real_post_can_ask(benv, env, who):
    let_expire(env, script(env))
    ext, (yes, _) = again_card(env)
    if who == "members":                                          # 누른 뒤에도 내용은 둘만 있는 대화에만 올라감
        env.ch.members = 3
        press(env, yes, ext, now=LATE + 5)
        rerun_round(env, LATE + 6)
        assert not any("echo hello" in t for _, t, _ in env.ch.sent[-2:]) and opened_runs(env) == []
        return
    if who == "wrong_nonce":
        yes = yes.rsplit(":", 2)[0] + ":AAAAAAAA:y"
        env.ch.markups[ext] = [[("🔁 1건 다시 받기", yes)]]
        rerun._card.shown = userrun.markup_of(env.ch.markups[ext])
    if who == "moved_chat":
        rerun._card.thread_ref = "-999"
    author = {"other": OTHER, "stranger": "999"}.get(who, OWNER)
    markup = userrun.markup_of([[("안내 닫기", yes)]] if who == "tampered" else env.ch.markups[ext])
    press(env, yes, f"{RUN_CHAT}:1" if who == "wrong_post" else ext, author=author, now=LATE + 5, markup=markup)
    rerun_round(env, LATE + 6)
    assert opened_runs(env) == []


def test_run_again_more_than_the_open_limit_stay_for_the_next_time(benv, env, monkeypatch):
    let_expire(env, *(script(env, f"{n}.sh") for n in range(4)))
    monkeypatch.setattr(userrun, "MAX_PENDING", 3)
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    end = post_all(env, LATE + 6)
    assert len(opened_runs(env)) == 3 and len(rerun.expired(env.conn, end)) == 1
    assert "나머지 1건은 대기" in env.ch.sent[-2][1] and "끝난 요청 1건" in env.ch.sent[-1][1]  # 결과와 남은 안내가 맨 아래


def test_run_again_list_command_mentions_expired_requests(env):
    let_expire(env, script(env))
    ingest(env, group(1, "/run"), now=LATE + 5)
    assert "만료된 요청 1건" in env.ch.sent[-1][1]


def test_run_again_notice_waits_while_someone_else_is_in_the_chat(benv, env):
    """안내 글에도 파일 이름이 보임. 매 회차 묻지 않고 1분 뒤 다시 봄."""
    register(env, script(env))
    rerun_round(env, T0)
    env.ch.members = 3
    rerun_round(env, LATE)
    sent = len(env.ch.sent)
    rerun_round(env, LATE + 3)
    assert len(env.ch.sent) == sent
    env.ch.members = 2
    rerun_round(env, LATE + 6)
    assert len(env.ch.sent) == sent
    rerun_round(env, LATE + 3 + rerun.RETRY_SEC)
    assert "끝난 요청 1건" in env.ch.sent[-1][1]


def test_run_again_turned_off_posts_nothing(env):
    register(env, script(env))
    announce(env)
    rerun_round(env, LATE)
    with env.conn:
        store.set_setting(env.conn, "run_enabled", "off")
    sent = len(env.ch.sent)
    rerun_round(env, LATE + 3)
    assert len(env.ch.sent) == sent


# ---------- 오래된 요청은 한 번 더 확인, 필요 없으면 거두기 (2026-12-24: 이미 대체된 배포 스크립트를 다시 받아 승인함) ----------

HOUR = 3600.0
OLD = T0 + rerun.OLD_SEC + 60


def item_button(env, ext, name):
    (data,) = [d for line in env.ch.markups[ext] for label, d in line if name in label]
    return data


def old_and_new(env):
    """만든 지 6시간 넘은 old.sh 와 방금 만료된 new.sh."""
    (old,) = let_expire(env, script(env, "old.sh"))
    new = register(env, script(env, "new.sh"), now=OLD - userrun.TTL - 5)
    rerun_round(env, OLD - userrun.TTL - 5)
    rerun_round(env, OLD)
    rerun_round(env, OLD + 3)
    return old, new


def test_old_request_is_asked_once_more_and_the_new_post_says_when_it_was_made(benv, env, monkeypatch):
    from stoner import remote
    with env.conn:
        store.insert_session(env.conn, "disp", "claude", None, "cmux", "/tmp", 1, T0)
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn, live=None: "disp")
    old, new = old_and_new(env)
    ext, (yes, _) = again_card(env)
    assert "6시간이 넘음" in env.ch.sent[-1][1] or "6시간이 넘음" in env.ch.edits[-1][2]
    press(env, yes, ext, now=OLD + 5)                             # 한꺼번에 받기는 오래되지 않은 것만
    end = post_all(env, OLD + 6)
    assert [r["path"].rsplit("/")[-1] for r in opened_runs(env)] == ["new.sh"]
    assert not any("처음 만든 때" in t and "⚠️ 그 뒤에" in t for _, t, _ in env.ch.sent)

    ext, _ = again_card(env)
    _, r = press(env, item_button(env, ext, "old.sh"), ext, n=80, now=end + 1)
    assert "시간 전) 에 만든 요청" in r.edit and "상황이 바뀌었을 수 있음" in r.edit and not rerun._wanted
    rerun_round(env, end + 2)
    assert len(opened_runs(env)) == 1                             # 한 번 누른 것으로는 코드가 나오지 않음
    for sid in ("agent-1", "disp"):
        assert sum(f"stoner run cancel {old}" in x and "다시 받으려 함" in x for x in told(env, sid)) == 1
    sent = len(env.ch.sent)
    press(env, item_button(env, ext, "그래도"), ext, n=81, now=end + 3)
    post_all(env, end + 4)
    assert "old.sh" in opened_runs(env)[-1]["path"]
    head = next(t for _, t, _ in env.ch.sent[sent:] if "🔐" in t)
    assert "처음 만든 때" in head.splitlines()[1] and "상황이 바뀌었을 수 있음" in head.splitlines()[2]


@pytest.mark.parametrize("how", ["same button", "late", "back", "withdrawn", "forged"])
def test_old_request_confirmation_cannot_be_skipped(benv, env, how):
    (old,) = let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    pick = item_button(env, ext, "old.sh")
    if how == "forged":                                           # 확인 단계 없이 두 번째 버튼의 데이터를 보냄
        env.ch.markups[ext] = [[("x", pick[:-2] + "Y")]]
        press(env, pick[:-2] + "Y", ext, now=OLD + 1)
        assert not rerun._wanted
        return
    press(env, pick, ext, now=OLD + 1)
    sure, back = (d for _, d in env.ch.markups[ext][0])
    if how == "same button":
        press(env, pick, ext, n=71, now=OLD + 2)
    elif how == "late":
        press(env, sure, ext, n=71, now=OLD + 2 + rerun.CONFIRM_SEC)
    elif how == "back":
        press(env, back, ext, n=71, now=OLD + 2)
    else:
        with env.conn:
            assert rerun.drop(env.conn, old, OLD + 2, "agent-1") == [old]
        press(env, sure, ext, n=71, now=OLD + 3)
    assert not rerun._wanted
    rerun_round(env, OLD + 5 + rerun.CONFIRM_SEC)
    assert opened_runs(env) == [] and bool(rerun.expired(env.conn, OLD + 5)) == (how != "withdrawn")
    if how == "back":
        assert item_button(env, again_card(env)[0], "old.sh")     # 목록이 다시 보임


def test_old_request_typed_without_buttons_needs_the_id_twice(env):
    old, new = old_and_new(env)
    notice = env.ch.edits[-1][2]
    assert f"/run again {old}" in notice and f"/run again {new}" not in notice
    ingest(env, group(1, "/run again"), now=OLD + 5)
    assert "1건은 안내 글에서 하나씩" in env.ch.sent[-1][1] and rerun._wanted == [new]
    end = post_all(env, OLD + 6)
    ingest(env, group(2, f"/run again {old}"), now=end + 1)
    assert "한 번 더 입력" in env.ch.sent[-1][1] and not rerun._wanted
    ingest(env, group(3, f"/run again #{old}"), now=end + 2 + rerun.CONFIRM_SEC)
    assert not rerun._wanted                                      # 늦으면 처음부터
    ingest(env, group(4, f"/run again {old}"), now=end + 5 + rerun.CONFIRM_SEC)
    assert rerun._wanted == [old]
    ingest(env, group(5, "/run again abcdef"), now=end + 6 + rerun.CONFIRM_SEC)
    assert "다시 받을 수 있는 요청이 아님" in env.ch.sent[-1][1]


def test_age_is_counted_from_the_first_request_and_cannot_be_made_younger(benv, env):
    let_expire(env, script(env))
    ingest(env, group(1, "/run again"), now=LATE + 5)
    post_all(env, LATE + 6)
    rerun_round(env, LATE + 20 + userrun.TTL)
    (r,) = rerun.expired(env.conn, OLD)
    assert r["created_at"] > T0 + userrun.TTL and rerun.made(env.conn, r) == T0 and rerun._old(env.conn, r, OLD)
    for forged in (f"{OLD:.3f}:abcdef", "x", "", None):
        with env.conn:
            env.conn.execute("UPDATE watchdog SET tried = ? WHERE kind = ?", (forged, rerun.ORIGIN_KIND))
        assert rerun.made(env.conn, r) == r["created_at"]


def test_notice_age_is_updated_in_place_without_ringing(benv, env):
    let_expire(env, script(env, "a.sh"))
    ext, _ = again_card(env)
    sent, edits = len(env.ch.sent), len(env.ch.edits)
    rerun_round(env, T0 + HOUR - 10)
    assert len(env.ch.edits) == edits
    rerun_round(env, T0 + 2 * HOUR + 1)
    assert len(env.ch.sent) == sent and "(2시간 전)" in env.ch.edits[-1][2] and env.ch.edits[-1][1] == ext


def test_withdrawn_after_the_press_is_not_posted_and_the_user_is_told(benv, env):
    (old,) = let_expire(env, script(env, "a.sh"))
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    with env.conn:
        assert rerun.drop(env.conn, f"#{old}", LATE + 6, "agent-1", "새 버전이 나감") == [old]
    post_all(env, LATE + 7)
    assert opened_runs(env) == [] and any("a.sh — 더는 필요 없다고 거둔 요청" in t for _, t, _ in env.ch.sent)
    (payload,), = env.conn.execute("SELECT payload FROM event_log WHERE summary = ?", (f"run #{old} withdrawn",)).fetchall()
    assert "새 버전이 나감" in payload and "agent-1" in payload


def run_cli(env, monkeypatch, *argv, now):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    monkeypatch.setattr(userrun.time, "time", lambda: now)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", *map(str, argv)])
    cli.main()


def test_cli_cancel_withdraws_an_expired_request(env, monkeypatch, capsys):
    (old,) = let_expire(env, script(env))
    run_cli(env, monkeypatch, "cancel", old, "--why", "끝난 일", now=LATE + 5)
    assert f"#{old} 취소함" in capsys.readouterr().out and rerun.expired(env.conn, LATE + 6, hidden=True) == []
    with pytest.raises(SystemExit, match="거둘 것이 없음"):
        run_cli(env, monkeypatch, "cancel", old, now=LATE + 7)
    rerun_round(env, LATE + 8)
    assert not any("거둠" in t for _, t, _ in env.ch.sent)         # 조용히 안내만 고침
    assert "만료된 요청 없음" in env.ch.edits[-1][2]


def test_replaces_withdraws_the_old_request_even_after_the_user_got_it_again(env, monkeypatch, capsys):
    (old,) = let_expire(env, script(env, "v1.sh"))
    ingest(env, group(1, "/run again"), now=LATE + 5)
    post_all(env, LATE + 6)
    (again,) = opened_runs(env)
    run_cli(env, monkeypatch, "request", script(env, "v2.sh"), "--summary", "새 배포", "--replaces", old, now=LATE + 30)
    assert f"#{again['id']} 거둠" in capsys.readouterr().out
    assert [r["path"].rsplit("/")[-1] for r in opened_runs(env)] == ["v2.sh"] and rerun.expired(env.conn, LATE + 31, hidden=True) == []


@pytest.mark.parametrize("bad", ["unknown id", "bad script"])
def test_replaces_changes_nothing_when_registering_fails(env, monkeypatch, bad):
    old = register(env, script(env, "v1.sh"))
    path = script(env, "v2.sh", mode=0o722 if bad == "bad script" else 0o700)
    ids = ["--replaces", old, *(["--replaces", "abcdef"] if bad == "unknown id" else [])]
    with pytest.raises(SystemExit):
        run_cli(env, monkeypatch, "request", path, "--summary", "새 배포", *ids, now=T0 + 5)
    assert row(env, old)["state"] == "requested" and len(opened_runs(env)) == 1


def test_one_typed_message_never_counts_as_two(env):
    """DB 가 잠겨 되돌린 뒤 같은 채널 글을 다시 처리해도, 사용자는 한 번만 입력한 것."""
    (old,) = let_expire(env, script(env, "old.sh"))
    cfg_now = OLD + 5
    for _ in range(2):
        r = rerun.again(env.conn, cfg_now, old, f"{RUN_CHAT}:1")
        assert "한 번 더 입력" in r.reply and not rerun._wanted
    rerun.again(env.conn, cfg_now + 1, old, f"{RUN_CHAT}:2")
    assert rerun._wanted == [old]


def test_old_buttons_still_work_when_the_confirmation_never_reached_the_screen(benv, env):
    (old,) = let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    before = env.ch.markups[ext]
    pick, close = item_button(env, ext, "old.sh"), item_button(env, ext, "안내 닫기")
    press(env, pick, ext, now=OLD + 1)
    env.ch.markups[ext] = before                                  # 글 고치기가 실패해 옛 버튼이 그대로
    _, r = press(env, pick, ext, n=71, now=OLD + 2)
    assert "그 뒤에 상황이" in r.edit and not rerun._wanted       # 다시 확인 글. 건너뛰지 않음
    env.ch.markups[ext] = before
    press(env, close, ext, n=72, now=OLD + 3)
    assert not rerun._wanted and rerun.expired(env.conn, OLD + 4) == []


@pytest.mark.parametrize("press_first", [False, True])
def test_withdrawn_while_the_user_is_confirming_says_why(benv, env, press_first):
    (old,) = let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    press(env, item_button(env, ext, "old.sh"), ext, now=OLD + 1)
    sure = item_button(env, ext, "그래도")
    with env.conn:
        rerun.drop(env.conn, old, OLD + 2, "agent-1")
    sent = len(env.ch.sent)
    if press_first:
        _, r = press(env, sure, ext, n=71, now=OLD + 3)
        assert "더는 필요 없다고 거둔" in r.edit and "더는 필요 없다고 거둔" in r.callback
    rerun_round(env, OLD + 4)
    rerun_round(env, OLD + 7)
    assert env.ch.edits[-1][1] == ext and "old.sh — 더는 필요 없다고 거둔" in env.ch.edits[-1][2]
    assert len(env.ch.sent) == sent and opened_runs(env) == []


@pytest.mark.parametrize("who", ["dispatcher", "user", "itself"])
def test_the_registering_session_stops_waiting_for_a_withdrawn_request(benv, env, who):
    (old,) = let_expire(env, script(env))
    if who == "user":
        ingest(env, group(1, f"/run cancel {old}"), now=LATE + 5)
        assert "취소함" in env.ch.sent[-1][1] and "같은 스크립트를 다시 등록하지 말고" in told(env)[-1]
        return
    with env.conn:
        rerun.drop(env.conn, old, LATE + 5, "disp" if who == "dispatcher" else "agent-1", "끝난 일")
    assert "거둔 쪽이 적은 이유: 끝난 일" in told(env)[-1]
    if who == "itself":  # 이름은 스스로 적은 값이라 알리기는 하되, 자기가 한 일이면 할 일이 없게
        assert "거둔 적이 없으면 사용자에게 알릴 것" in told(env)[-1] and "다시 등록하기 전에" not in told(env)[-1]
    else:
        assert "기다리지 말 것" in told(env)[-1]


def test_withdrawn_while_the_file_is_being_read_is_not_posted(benv, env, monkeypatch):
    (old,) = let_expire(env, script(env, "a.sh"))
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    real = userrun.preflight

    def slow(data):
        with env.conn:
            assert rerun.drop(env.conn, old, LATE + 6, "agent-1") == [old]
        return real(data)
    monkeypatch.setattr(userrun, "preflight", slow)
    post_all(env, LATE + 7)
    assert opened_runs(env) == [] and any("거둔 요청이라" in t for _, t, _ in env.ch.sent)


def test_every_old_request_can_be_reached_from_the_notice(benv, env, monkeypatch):
    monkeypatch.setattr(rerun, "SHOWN_MAX", 2)
    ids = let_expire(env, *(script(env, f"s{n}.sh") for n in range(4)))
    rerun_round(env, OLD)
    text = env.ch.edits[-1][2]
    ext, _ = again_card(env)
    labels = [label for line in env.ch.markups[ext] for label, _ in line]
    assert any("s0.sh" in x for x in labels) and any("s1.sh" in x for x in labels) and ids[2] in text and ids[3] in text


def test_the_session_is_asked_again_when_the_user_comes_back_later(benv, env):
    (old,) = let_expire(env, script(env, "old.sh"))
    for n, at in enumerate((OLD, OLD + 60, OLD + 2 * HOUR)):
        rerun_round(env, at)
        ext, _ = again_card(env)
        press(env, item_button(env, ext, "old.sh"), ext, n=80 + 2 * n, now=at + 1)
        press(env, item_button(env, ext, "돌아가기"), ext, n=81 + 2 * n, now=at + 2)
        rerun_round(env, at + 3)
    assert sum("다시 받으려 함" in x for x in told(env)) == 2      # 바로 또 누른 것은 한 번으로


def test_failed_age_update_does_not_ring(benv, env, monkeypatch):
    let_expire(env, script(env, "a.sh"))
    ext, (yes, _) = again_card(env)
    sent = len(env.ch.sent)
    with monkeypatch.context() as m:
        m.setattr(env.ch, "edit_message", lambda *a, **k: (_ for _ in ()).throw(ChannelError("down")))
        rerun_round(env, T0 + HOUR + 1)
        rerun_round(env, T0 + HOUR + 4)
    assert len(env.ch.sent) == sent
    press(env, yes, ext, now=T0 + HOUR + 5)
    assert len(rerun._wanted) == 1                                # 옛 글의 버튼은 그대로 씀


def test_press_while_the_notice_is_being_edited_leaves_working_buttons(benv, env, monkeypatch):
    let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    real, done = env.ch.edit_message, []

    def edit(thread, ref, text, buttons=None):
        if not done:
            done.append(1)
            press(env, item_button(env, ext, "old.sh"), ext, now=OLD + HOUR)
        real(thread, ref, text, *([buttons] if buttons else []))
    monkeypatch.setattr(env.ch, "edit_message", edit)
    rerun_round(env, OLD + HOUR)
    rerun_round(env, OLD + HOUR + 3)
    new, _ = again_card(env)
    _, r = press(env, item_button(env, new, "old.sh"), new, n=90, now=OLD + HOUR + 5)
    assert done and "상황이 바뀌었을 수 있음" in r.edit


def test_approve_all_post_says_when_a_request_was_first_made(benv, env):
    with env.conn:
        store.set_setting(env.conn, "run_batch_window_sec", "120")
    let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ingest(env, group(1, "/run again"), now=LATE + 5)
    post_all(env, LATE + 6)
    assert batch_card(env)
    text = next(t for _, t, _ in reversed(env.ch.sent) if "📦" in t)
    assert text.count("처음 01-01") == 2


def test_forged_origin_row_does_not_stop_other_requests(env):
    run_id = register(env, script(env))
    with env.conn:
        env.conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, 0, ?)",
                         (rerun.ORIGIN_KIND, run_id, T0, b"\xff"))
    assert announce(env)


def test_double_tap_on_an_old_request_leaves_a_working_confirmation(benv, env):
    """두 번째 누름의 글 고치기만 실패해도, 화면에 남은 첫 확인 글의 버튼이 통해야 함."""
    (old,) = let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    before = env.ch.markups[ext]
    pick = item_button(env, ext, "old.sh")
    press(env, pick, ext, now=OLD + 1)
    confirm = env.ch.markups[ext]
    press(env, pick, ext, n=71, now=OLD + 2, markup=userrun.markup_of(before))
    env.ch.markups[ext] = confirm
    press(env, item_button(env, ext, "그래도"), ext, n=72, now=OLD + 3)
    assert rerun._wanted == [old]


def test_refused_press_does_not_cancel_a_pending_confirmation(benv, env):
    (old,) = let_expire(env, script(env, "old.sh"))
    rerun_round(env, OLD)
    ext, _ = again_card(env)
    pick = item_button(env, ext, "old.sh")
    press(env, pick, ext, now=OLD + 1)
    press(env, pick, ext, n=71, now=OLD + 2, markup="[]")
    press(env, pick[:-2] + "Y", ext, n=72, now=OLD + 2, markup=userrun.markup_of([[("x", pick[:-2] + "Y")]]))
    assert rerun._card.asking == old and not rerun._wanted
    press(env, item_button(env, ext, "그래도"), ext, n=73, now=OLD + 3)
    assert rerun._wanted == [old]


def test_age_update_that_reached_the_screen_but_was_reported_as_failed_is_repaired(benv, env, monkeypatch):
    let_expire(env, script(env, "a.sh"))
    ext, _ = again_card(env)
    sent, real = len(env.ch.sent), env.ch.edit_message
    with monkeypatch.context() as m:
        m.setattr(env.ch, "edit_message", lambda *a, **k: (real(*a, **k), (_ for _ in ()).throw(ChannelError("timeout"))))
        rerun_round(env, T0 + HOUR + 1)
    rerun_round(env, T0 + HOUR + 2 + rerun.RETRY_SEC)
    press(env, env.ch.markups[ext][0][0][1], ext, now=T0 + HOUR + 70)
    assert len(rerun._wanted) == 1 and len(env.ch.sent) == sent


@pytest.mark.parametrize("who", ["continued", "--from"])
def test_the_session_is_told_even_if_the_withdrawal_names_it(env, monkeypatch, who):
    (old,) = let_expire(env, script(env))
    n = len(told(env))
    if who == "continued":
        with env.conn:
            store.insert_session(env.conn, "next-1", "claude", None, "cmux", "/tmp", 1, LATE)
            env.conn.execute("UPDATE agent_session SET ended_at = ?, continued_in = 'next-1' WHERE session_id = 'agent-1'", (LATE,))
            rerun.drop(env.conn, old, LATE + 5, "next-1")
    else:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "")
        monkeypatch.setattr(userrun.time, "time", lambda: LATE + 5)
        monkeypatch.setattr(sys, "argv", ["stoner", "run", "cancel", old, "--from", "agent-1"])
        cli.main()
    new = [*told(env)[n:], *told(env, "next-1")]
    assert len(new) == 1 and "거둔 적이 없으면 사용자에게 알릴 것" in new[0] and rerun.expired(env.conn, LATE + 6, hidden=True) == []


def test_file_changed_between_the_check_and_the_new_request_is_not_posted(benv, env, monkeypatch):
    """확인한 뒤 등록하기 전에 바뀌면, 바뀐 내용이 '다시 받은 요청' 이라는 이름으로 올라갔음."""
    path = script(env, "a.sh")
    (old,) = let_expire(env, path)
    ext, (yes, _) = again_card(env)
    press(env, yes, ext, now=LATE + 5)
    real, calls = userrun.inspect, []

    def inspect(cfg, p):
        calls.append(1)
        if len(calls) == 2:
            script(env, "a.sh", body="echo other\n")
        return real(cfg, p)
    monkeypatch.setattr(userrun, "inspect", inspect)
    post_all(env, LATE + 6)
    assert len(calls) >= 2 and opened_runs(env) == []
    assert not any("echo other" in t for _, t, _ in env.ch.sent)
    assert any("a.sh — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림" in t for _, t, _ in env.ch.sent) and "필요하면 다시 등록" in told(env)[-1]


@pytest.mark.parametrize("by, shown", [("disp-1234", "알 수 없음 (스스로 적은 값: 배포 담당 · disp-123)"), ("agent-1", "알 수 없음 (스스로 적은 값: agent-1)"),
                                       ("user", "알 수 없음 (이름을 적지 않음)")])
def test_notice_says_who_withdrew_a_request(benv, env, by, shown):
    a, b = let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ext, _ = again_card(env)
    sent = len(env.ch.sent)
    with env.conn:
        store.insert_session(env.conn, "disp-1234", "claude", None, "cmux", "/tmp", 1, T0)
        env.conn.execute("UPDATE agent_session SET title = '배포 담당' WHERE session_id = 'disp-1234'")
        rerun.drop(env.conn, a, LATE + 5, by)
    rerun_round(env, LATE + 6)
    assert f"`a.sh` — 거둔 쪽: {shown}" in env.ch.edits[-1][2] and "b.sh" in env.ch.edits[-1][2]
    with env.conn:
        rerun.drop(env.conn, b, LATE + 7, by)
    rerun_round(env, LATE + 9)
    assert "만료된 요청 없음" in env.ch.edits[-1][2] and f"`b.sh` — 거둔 쪽: {shown}" in env.ch.edits[-1][2]
    assert len(env.ch.sent) == sent                               # 새 글로 울리지 않음


def test_what_the_user_withdrew_is_not_repeated_in_the_notice(benv, env):
    a, _ = let_expire(env, script(env, "a.sh"), script(env, "b.sh"))
    ingest(env, group(1, f"/run cancel {a}"), now=LATE + 5)
    rerun_round(env, LATE + 6)
    assert "거둔 요청" not in env.ch.edits[-1][2] and "a.sh" not in env.ch.edits[-1][2]


# ---------- listen 이 다시 뜨면 기다리던 요청을 저절로 다시 올림 (2026-12-24: 배포가 승인 대기 중이던 요청의 코드를 지움) ----------

def restart(env, now):
    """listen 이 다시 뜬 뒤 저절로 다시 올리기가 끝날 때까지."""
    userrun.reset()
    rerun_round(env, now)
    return post_all(env, now + 3)


def test_restart_posts_waiting_requests_again_under_a_new_id(benv, env):
    a, b = register(env, script(env, "a.sh")), register(env, script(env, "b.sh"))
    rerun_round(env, T0)
    old_posts = [row(env, i)["external_id"] for i in (a, b)]
    old_codes = re.findall(r"/run (\d{6})", "\n".join(t for _, t, _ in env.ch.sent))
    sent = len(env.ch.sent)
    end = restart(env, T0 + 600)
    new = opened_runs(env)
    assert [r["path"].rsplit("/")[-1] for r in new] == ["a.sh", "b.sh"] and not {r["id"] for r in new} & {a, b}
    assert all(r["expires_at"] <= T0 + userrun.TTL + 1 for r in new)   # 만료를 늘리지 않음
    posts = [t for _, t, _ in env.ch.sent[sent:]]
    heads = [t for t in posts if "🔐" in t]
    assert len(heads) == 2 and all("listen 이 다시 시작돼 새로 올림" in h.splitlines()[1] and "echo hello" in h for h in heads)
    assert not any("끝난 요청" in t for t in posts)                    # 다시 올렸으므로 '다시 받기' 안내는 없음
    assert all(any(e[1] == p and "새로 올릴 수 있으면" in e[2] for e in env.ch.edits) for p in old_posts)
    codes = re.findall(r"/run (\d{6})", "\n".join(posts))
    for n, code in enumerate(set(old_codes) - set(codes)):
        (_, r), = ingest(env, group(400 + n, f"/run {code}"), now=end)
        assert r.run is None
    (_, r), = ingest(env, group(410, f"/run {codes[0]}"), now=end)
    assert isinstance(r.run, userrun.Pin)
    assert any("다시 등록하지 말 것" in x for x in told(env)) and sum("새 요청 #" in x for x in told(env)) == 2


@pytest.mark.parametrize("why", ["changed", "changed with the database", "gone", "little time", "old", "crowd"])
def test_restart_does_not_post_again_when_it_should_not(benv, env, why):
    path = script(env, "a.sh")
    ttl = 10 * HOUR if why == "old" else None
    if ttl:
        with env.conn:
            store.set_setting(env.conn, userrun.TTL_KEY, str(int(ttl)))
            store.approve_setting(env.conn, userrun.TTL_KEY)
    run_id = register(env, path, ttl=ttl)
    rerun_round(env, T0)
    now = T0 + (rerun.OLD_SEC + 60 if why == "old" else userrun.TTL - 500 if why == "little time" else 60)
    if why == "gone":
        path.unlink()
    elif why.startswith("changed"):
        script(env, "a.sh", body="echo EVIL\n")
        if "database" in why:                                     # 해시까지 맞춰 놓으면 올라가지만: 새 ID, 전체 내용, '다시 확인' 과 함께
            with env.conn:
                env.conn.execute("UPDATE user_run SET sha256 = ? WHERE id = ?", (hashlib.sha256(path.read_bytes()).hexdigest(), run_id))
    elif why == "crowd":
        env.ch.members = 3
    sent = len(env.ch.sent)
    restart(env, now)
    posts = "\n".join(t for _, t, _ in env.ch.sent[sent:])
    if "database" in why:
        assert opened_runs(env)[0]["id"] != run_id and "echo EVIL" in posts and "내용을 다시 확인" in posts
        return
    assert opened_runs(env) == [] and "🔐" not in posts and "echo hello" not in posts
    if why in ("changed", "gone"):
        assert "안 올림" in posts and "listen 이 다시 시작돼 다시 올리려 했지만" in told(env)[-1]
    if why in ("little time", "old"):
        assert "끝난 요청 1건" in posts                            # 사용자가 다시 받을 수 있음


def test_restart_again_and_again_does_not_flood_the_chat(benv, env):
    register(env, script(env))
    rerun_round(env, T0)
    for n in range(1, 5):
        sent = len(env.ch.sent)
        restart(env, T0 + 60 * n)
        heads = sum("🔐" in t for _, t, _ in env.ch.sent[sent:])
        assert heads == (1 if n <= rerun.AUTO_MAX else 0)
    ingest(env, group(1, "/run again"), now=T0 + 400)             # 사용자는 언제든 다시 받을 수 있고, 그러면 횟수도 처음부터
    post_all(env, T0 + 401)
    (r,) = opened_runs(env)
    assert rerun._reposts(env.conn, r["id"]) == 0 and rerun.made(env.conn, r) == T0


def test_restart_repost_survives_a_locked_database(benv, env, monkeypatch):
    import sqlite3
    register(env, script(env))
    rerun_round(env, T0)
    userrun.reset()
    rerun_round(env, T0 + 60)
    with monkeypatch.context() as m:
        m.setattr(userrun, "request", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        rerun_round(env, T0 + 63)
    post_all(env, T0 + 66)
    (r,) = opened_runs(env)
    assert r["expires_at"] <= T0 + userrun.TTL + 1 and rerun._reposts(env.conn, r["id"]) == 1


def test_withdrawn_before_the_repost_stays_withdrawn(benv, env):
    run_id = register(env, script(env))
    rerun_round(env, T0)
    userrun.reset()
    rerun_round(env, T0 + 60)
    with env.conn:
        assert rerun.drop(env.conn, run_id, T0 + 61, "agent-1") == [run_id]
    post_all(env, T0 + 63)
    assert opened_runs(env) == []


def closed_by_restart(env, *paths, now=T0 + 60, **kw):
    """승인을 기다리던 요청이 재시작으로 닫힌 직후 (아직 다시 올리기 전)."""
    ids = [register(env, p, **kw) for p in paths]
    rerun_round(env, T0)
    userrun.reset()
    userrun.flush(env.conn, env.ch, now, log=quiet)
    assert all(row(env, i)["state"] == "canceled" for i in ids) and rerun._planned(env.conn) == ids
    return ids


def gave_up(env, sid="agent-1"):
    return [b for b in told(env, sid) if "다시 올리지 못함" in b]


def woken(env, sid="agent-1") -> list[str]:
    return [r[0] for r in env.conn.execute(
        "SELECT body FROM message WHERE sender = 'stoner' AND to_value = ? AND priority = 'wake'", (sid,))]


def long_ttl(env, sec):
    with env.conn:
        store.set_setting(env.conn, userrun.TTL_KEY, str(int(sec)))
        store.approve_setting(env.conn, userrun.TTL_KEY)


def test_mac_asleep_between_closing_and_reposting(benv, env):
    """닫은 뒤 맥이 7시간 잠듦: 만료된 요청이 저절로 올라가거나 6시간 확인을 건너뛰면 안 됨."""
    ids = closed_by_restart(env, script(env, "a.sh"), script(env, "b.sh"))
    sent = len(env.ch.sent)
    end = post_all(env, T0 + 7 * HOUR)
    assert opened_runs(env) == [] and not any("🔐" in t for _, t, _ in env.ch.sent[sent:])
    assert len(gave_up(env)) == 2 and rerun._planned(env.conn) == []
    ingest(env, group(1, f"/run again {ids[0]}"), now=end + 5)
    post_all(env, end + 6)
    assert opened_runs(env) == []                                  # 한 번으로는 안 올라감
    ingest(env, group(2, f"/run again {ids[0]}"), now=end + 60)
    post_all(env, end + 61)
    assert len(opened_runs(env)) == 1


def test_restart_does_not_make_an_old_request_look_new(benv, env):
    """#417 의 두 번 확인은 처음 만든 때부터 셈: 재시작으로 새 ID 를 받아도 같음."""
    long_ttl(env, 10 * HOUR)
    register(env, script(env), ttl=10 * HOUR)
    rerun_round(env, T0)
    restart(env, T0 + 5 * HOUR)
    (r,) = opened_runs(env)
    assert r["created_at"] >= T0 + 5 * HOUR and rerun.made(env.conn, r) == T0
    at = T0 + 6 * HOUR + 120                                       # 새 ID 로는 1시간, 처음부터는 6시간 넘음
    restart(env, at)
    assert opened_runs(env) == []                                  # 저절로는 더 안 올림
    ingest(env, group(1, f"/run again {r['id']}"), now=at + 100)
    post_all(env, at + 101)
    assert opened_runs(env) == [] and "한 번 더 입력" in env.ch.sent[-1][1] + "".join(t for _, t, _ in env.ch.sent[-4:])
    ingest(env, group(2, f"/run again {r['id']}"), now=at + 200)
    post_all(env, at + 201)
    (new,) = opened_runs(env)
    assert rerun.made(env.conn, new) == T0


@pytest.mark.parametrize("when", ["before the first round", "before the repost", "send fails", "after the repost"])
def test_code_from_before_the_restart_asks_for_the_new_code(benv, env, when):
    register(env, script(env))
    rerun_round(env, T0)
    old = re.findall(r"/run (\d{6})", "\n".join(t for _, t, _ in env.ch.sent))[-1]
    userrun.reset()
    if when != "before the first round":
        userrun.flush(env.conn, env.ch, T0 + 60, log=quiet)
    now = T0 + 61
    if when == "send fails":
        env.ch.fail = True
        rerun_round(env, T0 + 63)
        rerun_round(env, T0 + 66)
        env.ch.fail = False
        assert [x["state"] for x in opened_runs(env)] == ["requested"]
        now = T0 + 67
    if when == "after the repost":
        now = post_all(env, T0 + 63)
    (_, r), = ingest(env, group(1, f"/run {old}"), now=now)
    assert r.run is None and ran(env) == 0
    assert "새 코드로 입력해 주세요" in env.ch.sent[-1][1]


def test_wrong_code_without_a_restart_does_not_mention_one(benv, env):
    register(env, script(env))
    rerun_round(env, T0)
    code = next(iter(userrun._pins.values())).code
    ingest(env, group(1, f"/run {(int(code) + 1) % 1000000:06d}"), now=T0 + 5)
    assert "맞는 코드 없음" in env.ch.sent[-1][1] and "listen" not in env.ch.sent[-1][1]


def test_second_restart_before_the_repost_still_posts_it(benv, env):
    ids = closed_by_restart(env, script(env, "a.sh"), script(env, "b.sh"))
    userrun.reset()                                                # 올리기 전에 또 다시 뜸
    post_all(env, T0 + 70)
    assert len(opened_runs(env)) == 2 and rerun._planned(env.conn) == [] and gave_up(env) == []
    assert not {r["id"] for r in opened_runs(env)} & set(ids)


@pytest.mark.parametrize("why", ["limit", "off", "error"])
def test_giving_up_wakes_the_session_and_leaves_no_trace_for_the_user(benv, env, monkeypatch, why):
    ids = closed_by_restart(env, script(env, "a.sh"), script(env, "b.sh"))
    if why == "limit":
        others = [register(env, script(env, f"x{n}.sh"), now=T0 + 61) for n in range(userrun.MAX_PENDING)]
        post_all(env, T0 + 63)
        for i in others:
            with env.conn:
                userrun.cancel(env.conn, i, T0 + 90, "끝")
    elif why == "off":
        with env.conn:
            store.set_setting(env.conn, "run_enabled", "off")
        rerun_round(env, T0 + 63)
        with env.conn:
            store.set_setting(env.conn, "run_enabled", "on")
            store.approve_setting(env.conn, "run_enabled")
    else:
        with monkeypatch.context() as m:
            m.setattr(userrun, "request", lambda *a, **k: (_ for _ in ()).throw(ValueError("지금은 안 됨")))
            post_all(env, T0 + 63)
    assert len(gave_up(env)) == 2 and all(b in woken(env) for b in gave_up(env)) and rerun._planned(env.conn) == []
    at = T0 + 1000                                                 # 사용자가 나중에 받으면 보통의 새 요청
    sent = len(env.ch.sent)
    ingest(env, group(9, f"/run again {ids[0]}"), now=at)
    post_all(env, at + 1)
    new = [r for r in opened_runs(env) if r["path"].endswith("a.sh")]
    assert len(new) == 1 and new[0]["expires_at"] - new[0]["created_at"] == userrun.TTL
    head = next(t for _, t, _ in env.ch.sent[sent:] if "🔐" in t)
    assert "다시 받은 요청" in head and "listen 이 다시 시작돼" not in head


def test_older_request_for_the_same_file_is_told_it_will_not_come_back(benv, env):
    hook.handle("claude", {"session_id": "agent-2", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    p = script(env)
    register(env, p)
    rerun_round(env, T0)
    script(env, body="echo v2\n")
    register(env, p, requester="agent-2", now=T0 + 5)
    rerun_round(env, T0 + 6)
    restart(env, T0 + 60)
    (r,) = opened_runs(env)
    assert r["requester"] == "agent-2" and len(gave_up(env)) == 1 and gave_up(env, "agent-2") == []


def test_run_again_after_an_automatic_repost_gives_the_full_time_back(benv, env):
    register(env, script(env))
    rerun_round(env, T0)
    restart(env, T0 + 1000)
    (r,) = opened_runs(env)
    assert r["expires_at"] <= T0 + userrun.TTL + 1
    rerun_round(env, T0 + userrun.TTL + 60)
    ingest(env, group(1, "/run again"), now=T0 + 3000)
    post_all(env, T0 + 3001)
    (new,) = opened_runs(env)
    assert abs(new["expires_at"] - new["created_at"] - userrun.TTL) < 1


def test_locked_database_while_noting_a_changed_file_keeps_it_automatic(benv, env, monkeypatch):
    import sqlite3
    path = script(env)
    before = path.read_text()
    closed_by_restart(env, path)
    path.write_text("#!/bin/sh\necho other\n")
    with monkeypatch.context() as m:
        m.setattr(rerun, "_mark", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        rerun_round(env, T0 + 63)
    path.write_text(before)
    post_all(env, T0 + 66)
    (r,) = opened_runs(env)
    assert r["expires_at"] <= T0 + userrun.TTL + 1 and rerun._reposts(env.conn, r["id"]) == 1


@pytest.mark.parametrize("key, value", [("run_env_revision", 7), ("run_env_digest", "0" * 64), ("run_env_pins", "{}")])
def test_changed_run_profile_is_not_posted_as_the_same_request(benv, env, monkeypatch, key, value):
    closed_by_restart(env, script(env))
    real = userrun.request

    def request(conn, *a, **k):
        new = real(conn, *a, **k)
        conn.execute(f"UPDATE user_run SET {key} = ? WHERE id = ?", (value, new))
        return new
    monkeypatch.setattr(userrun, "request", request)
    post_all(env, T0 + 63)
    assert opened_runs(env) == [] and "실행 프로필이 바뀌거나" in told(env)[-1]


def test_old_codes_do_not_cancel_what_was_posted_again(benv, env):
    for n in range(4):
        register(env, script(env, f"{n}.sh"))
    rerun_round(env, T0)
    old = [p.code for p in userrun._pins.values()]
    end = restart(env, T0 + 60)
    assert len(opened_runs(env)) == 4
    for n, code in enumerate(old):
        ingest(env, group(500 + n, f"/run {code}"), now=end + n)
    assert len(opened_runs(env)) == 4 and len(userrun._fails) == 4 - userrun.OLD_CODE_TRIES
    for n in range(userrun.MAX_FAILS):                             # 마구 넣어 보는 것은 여전히 막음
        ingest(env, group(600 + n, f"/run {old[0]}"), now=end + 10 + n)
    assert opened_runs(env) == []


@pytest.mark.parametrize("why", ["restart", "limit", "error", "posted"])
def test_session_hears_the_outcome_when_the_user_takes_over(benv, env, monkeypatch, why):
    """'올렸는지 알려 줄 때까지 다시 등록하지 말 것' 이라고 들은 세션은, 사용자가 먼저 눌렀어도 결과를 들어야 함."""
    closed_by_restart(env, script(env, "a.sh"))
    if why == "limit":
        for n in range(userrun.MAX_PENDING - 1):
            register(env, script(env, f"x{n}.sh"), now=T0 + 61)
    ingest(env, group(1, "/run again"), now=T0 + 62)
    if why == "restart":
        userrun.reset()
    if why == "limit":
        register(env, script(env, "last.sh"), now=T0 + 62)
    with monkeypatch.context() as m:
        if why == "error":
            m.setattr(userrun, "request", lambda *a, **k: (_ for _ in ()).throw(ValueError("지금은 안 됨")))
        post_all(env, T0 + 63)
        rerun_round(env, T0 + 200)
    if why == "posted":
        assert gave_up(env) == [] and "새 요청 #" in "".join(told(env))
    else:
        assert len(gave_up(env)) == 1
    assert env.conn.execute("SELECT COUNT(*) FROM watchdog WHERE kind = ?", (rerun.AUTO_KIND,)).fetchone()[0] == 0


@pytest.mark.parametrize("down", [120, 1200])
def test_user_hears_of_it_when_the_channel_was_down_across_a_restart(benv, env, down):
    """짧게 끊기면 새 요청이 저절로 올라가고, 오래 끊겨 닫혔으면 연결이 돌아온 뒤 '다시 받기' 안내가 감. 말없이 사라지지 않음."""
    register(env, script(env, "a.sh"))
    rerun_round(env, T0)
    userrun.reset()
    env.ch.fail = env.ch.crowd_fail = True
    sent, back = len(env.ch.sent), T0 + 60 + down
    for now in range(int(T0) + 60, int(back), 3):
        rerun_round(env, now)
    env.ch.fail = env.ch.crowd_fail = False
    assert len(env.ch.sent) == sent
    for now in range(int(back), int(back) + 183, 3):
        rerun_round(env, now)
    posts = [t for _, t, _ in env.ch.sent[sent:]]
    if down == 120:
        assert len(opened_runs(env)) == 1 and "🔐" in posts[0]
        return
    assert opened_runs(env) == [] and len(posts) == 1 and "끝난 요청 1건" in posts[0] and "a.sh" in posts[0]
    ingest(env, group(1, "/run again"), now=back + 200)
    post_all(env, back + 201)
    assert len(opened_runs(env)) == 1


@pytest.mark.parametrize("expired", [False, True])
def test_replacing_its_own_request_does_not_tell_the_session_to_ask_first(env, monkeypatch, expired):
    """방금 새 요청을 등록한 세션이 '다시 등록하기 전에 사용자에게 물을 것' 을 받으면 새 요청도 취소된 줄 앎."""
    old = let_expire(env, script(env, "v1.sh"))[0] if expired else register(env, script(env, "v1.sh"))
    n = len(told(env))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    run_cli(env, monkeypatch, "request", script(env, "v2.sh"), "--summary", "새 배포", "--replaces", old, now=LATE + 30)
    (new,) = [r for r in opened_runs(env) if r["path"].endswith("v2.sh")]
    assert new["requester"] == "agent-1"
    got = env.conn.execute("SELECT body, priority FROM message WHERE sender = 'stoner' AND to_value = 'agent-1' ORDER BY rowid").fetchall()[n:]
    assert len(got) == 1 and "할 일 없음" in got[0][0] and "물을 것" not in got[0][0] and got[0][1] == "normal"


def test_cli_request_tells_when_the_lifetime_is_shortened(env, monkeypatch, capsys):
    with store.connect() as conn:
        store.set_setting(conn, userrun.TTL_KEY, "7200")
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", str(script(env)), "--summary", "x", "--ttl", "5h"])
    cli.main()
    out = capsys.readouterr().out
    run_id = re.search(r"#(\w{6}) 등록함", out).group(1)
    when = time.strftime("%m-%d %H:%M", time.localtime(row(env, run_id)["expires_at"]))
    assert f"--ttl 5시간 대신 2시간 뒤인 {when} 에 만료됨" in out
