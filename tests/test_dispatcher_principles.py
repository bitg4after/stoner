"""새 dispatcher 의 고정 폴더(dispatcher_cwd)와 원칙 파일(dispatcher_principles) — ingress.dispatcher_start."""
import pytest

from stoner import ingress, store


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def setv(conn, key, value):
    with conn:
        store.set_setting(conn, key, value)


def test_default_is_work_folder_and_builtin_principles(conn, tmp_path):
    """설정이 비었으면 stoner 에 든 기본 원칙이 글 그대로 들어감 (파일을 읽게 하지 않음). 규칙 뒤·시작 순서 앞."""
    cwd, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    base, body = ingress.dispatcher_prompt(), ingress.default_principles()
    assert cwd == str(tmp_path) and warn is None
    assert body.startswith("# dispatcher 원칙") and body in prompt and "원칙 파일 `" not in prompt
    assert prompt.startswith(base.rpartition("\n\n")[0]) and prompt.endswith(base.rpartition("\n\n")[2])
    assert prompt.index("10.") < prompt.index("stoner 기본 dispatcher 원칙이다") < prompt.index(body) < prompt.index("①")
    assert "위 규칙과 어긋나면 위 규칙을 따른다" in prompt


@pytest.mark.parametrize("off", ["off", "OFF", "none"])
def test_off_starts_without_principles(conn, tmp_path, off):
    setv(conn, ingress.DISPATCHER_PRINCIPLES, off)
    _, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert prompt == ingress.dispatcher_prompt() and warn is None


@pytest.mark.parametrize(("lang", "reference_rule"), [
    ("ko", "읽기만 하는 중복·오래된 참고 알림에는 건별 `ack` 를 호출하지 말 것."),
    ("en", "Skip individual `ack` calls for duplicate or old reference notifications you only read."),
])
def test_dispatcher_skips_ack_for_read_only_reference_notifications(conn, monkeypatch, lang, reference_rule):
    monkeypatch.setenv("STONER_LANG", lang)
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "off")
    _, prompt, _ = ingress.dispatcher_start(conn)
    handoff_rule = next(line for line in prompt.splitlines() if line.startswith("6. "))
    assert reference_rule in handoff_rule
    assert "`stoner ack <id> --state accepted`" in handoff_rule and "`completed`" in handoff_rule
    assert reference_rule in ingress.default_principles()


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_builtin_principles_are_general(monkeypatch, lang):
    """기본 원칙에는 개인·프로젝트 고유 내용(경로·서버·도구 이름)과 시작 순서 표시가 없음. 두 언어의 구성이 같음."""
    monkeypatch.setenv("STONER_LANG", lang)
    body = ingress.default_principles()
    import re
    # 개인 경로·메일 주소·특정 도구·채널 이름·시작 순서 표시가 없음 (일반 원칙만)
    assert not re.search(r"(?:/Users/|/home/|~/)\S", body)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", body)
    for word in ("cmux", "Telegram", "텔레그램", "Slack", "①", "②", "[승인]"):
        assert word not in body, word
    assert body.count("\n## ") == 8 and len(body) < 6800
    monkeypatch.setenv("STONER_LANG", "en" if lang == "ko" else "ko")
    other = ingress.default_principles()
    assert other != body and other.count("\n- ") == body.count("\n- ")


def test_user_file_is_read_after_builtin_principles(conn, tmp_path):
    """내 원칙 파일은 기본 원칙을 대신하지 않고 그 뒤에 더함: 규칙 → 기본 원칙 → 내 파일 → ① 시작 순서."""
    (tmp_path / "P.md").write_text("x")
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "P.md")
    _, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    body = ingress.default_principles()
    assert warn is None and body in prompt and "P.md` 를 읽고" in prompt
    assert prompt.index("10.") < prompt.index(body) < prompt.index("사용자 원칙 파일 `") < prompt.index("①")
    assert "기본 원칙과 어긋나면 그 파일을, 위 규칙과 어긋나면 위 규칙을 따른다" in prompt
    # 안전 절은 내 파일로 약하게 못 함 (안내 줄과 원칙 본문 둘 다)
    for where in (prompt[prompt.index("사용자 원칙 파일 `"):], body):
        assert "'사용자가 누구인가'·'승인 없이 하지 않는 일'·'보안과 안정'" in where and "약하게 할 수 없다" in where


def test_role_principles_prints_builtin(monkeypatch, capsys):
    import sys

    from stoner import cli
    monkeypatch.setattr(sys, "argv", ["stoner", "role", "--principles"])
    cli.main()
    assert capsys.readouterr().out.strip() == ingress.default_principles()


def test_fixed_folder_and_principles_are_read_first(conn, tmp_path):
    home = tmp_path / "repo"
    (home / ".brief").mkdir(parents=True)
    (home / ".brief" / "DISPATCHER.md").write_text("# 원칙\n")
    setv(conn, ingress.DISPATCHER_CWD, str(home))
    setv(conn, ingress.DISPATCHER_PRINCIPLES, ".brief/DISPATCHER.md")  # 상대 경로는 dispatcher_cwd 기준
    cwd, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    path = (home / ".brief" / "DISPATCHER.md").resolve()
    assert cwd == str(home.resolve()) and warn is None
    assert f"원칙 파일 `{path}` 를 읽고" in prompt and "위 규칙을 따른다" in prompt
    base = ingress.dispatcher_prompt()
    # 규칙 뒤, 마지막 대기 지시 앞에 들어감 (원래 안내문은 그대로)
    assert prompt.startswith(base.rpartition("\n\n")[0]) and prompt.endswith(base.rpartition("\n\n")[2])
    assert prompt.index(str(path)) > prompt.index("10.")


def test_missing_principles_file_warns_and_uses_builtin_only(conn, tmp_path):
    setv(conn, ingress.DISPATCHER_PRINCIPLES, str(tmp_path / "nope.md"))
    cwd, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    # 지정한 파일이 없으면 경고하고 기본 원칙으로
    assert ingress.default_principles() in prompt and "nope.md" not in prompt
    assert "원칙 파일 없음" in warn and "nope.md" in warn and "기본 원칙만으로" in warn


def test_missing_folder_falls_back_with_warning(conn, tmp_path):
    setv(conn, ingress.DISPATCHER_CWD, str(tmp_path / "gone"))
    cwd, _, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert cwd == str(tmp_path) and "dispatcher_cwd 폴더 없음" in warn


def test_principles_outside_folder_is_used_but_warned(conn, tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "P.md").write_text("x")
    setv(conn, ingress.DISPATCHER_CWD, str(tmp_path / "repo"))
    setv(conn, ingress.DISPATCHER_PRINCIPLES, str(tmp_path / "P.md"))
    _, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert str((tmp_path / "P.md").resolve()) in prompt and "확인 창이 뜰 수 있음" in warn


def test_english_line(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    (tmp_path / "P.md").write_text("x")
    setv(conn, ingress.DISPATCHER_PRINCIPLES, str(tmp_path / "P.md"))
    _, prompt, _ = ingress.dispatcher_start(conn, str(tmp_path))
    assert prompt.startswith("You are the stoner dispatcher") and "read the user's principles file" in prompt
    assert prompt.index("# Dispatcher principles") < prompt.index("read the user's principles file")
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "")
    _, prompt, _ = ingress.dispatcher_start(conn, str(tmp_path))
    assert "Below are stoner's default dispatcher principles" in prompt and "# Dispatcher principles" in prompt
    assert "dispatcher 원칙" not in prompt


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_start_steps_are_always_in_prompt_after_principles(conn, tmp_path, monkeypatch, lang):
    """원칙 파일이 없어도 ① 열린 메모 ② 최근 24시간 inbox 순서는 늘 들어감. 있으면 원칙 파일 → ① → ② 순서."""
    monkeypatch.setenv("STONER_LANG", lang)
    _, plain, _ = ingress.dispatcher_start(conn, str(tmp_path))
    step1, step2 = plain.index("①"), plain.index("②")
    assert step1 < plain.index("`stoner memo --by-kind`", step1) < step2 \
        < plain.index("`stoner inbox --all --since 24h`", step2)
    assert "[APPROVED]" in plain and "[PENDING]" in plain and "[DONE]" in plain and "handoff/submitted" in plain
    assert "--kind approved --source" in plain  # 승인은 사용자 메시지 근거로만
    assert "[승인]" not in plain and "[완료 기록]" not in plain  # 머리표는 한글 안내문에서도 영어
    (tmp_path / "P.md").write_text("x")
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "P.md")
    _, prompt, _ = ingress.dispatcher_start(conn, str(tmp_path))
    assert prompt.index("P.md") < prompt.index("①") < prompt.index("②")


def test_inbox_since_shows_only_recent_with_full_channel_sender(conn, monkeypatch, capsys):
    import sys
    import time

    from stoner import cli, mailbox
    now = time.time()
    with conn:
        for mid, age in (("old", 30 * 3600), ("new", 3600)):
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, priority, state, created_at) "
                         "VALUES (?, 'handoff', 'external:telegram', 'role', 'dispatcher', ?, 'wake', 'submitted', ?)",
                         (mid, f"요청 {mid}", now - age))
    assert [m.id for m, _, _ in mailbox.inbox(conn, None, since=now - 24 * 3600)] == ["new"]
    monkeypatch.setattr(sys, "argv", ["stoner", "inbox", "--all", "--since", "24h"])
    cli.main()
    out = capsys.readouterr().out
    assert "#new" in out and "#old" not in out and "[handoff/submitted]" in out and "external:telegram" in out
    assert cli._duration("90m") == 5400 and cli._duration("2d") == 172800 and cli._duration("24") == 86400
    with pytest.raises(Exception):
        cli._duration("soon")


def test_settings_are_watched_and_configurable():
    from stoner import cli
    for key in (ingress.DISPATCHER_CWD, ingress.DISPATCHER_PRINCIPLES):
        assert key in ingress.WATCHED_SETTINGS and key in cli.CONFIG_KEYS


def test_guide_matches_reply_behaviour(monkeypatch):
    """답장은 승인한 상대에게 [보내기] 확인 없이 게시됨 (flush_outbound 의 peers_of 예외) — 문서가 '다시 확인' 이라 하지 않게.
    dispatcher 안내문은 from external:net 을 사용자 본인으로 보지 않게 (사후 리뷰 ④)."""
    from stoner import ingress
    from stoner.agentnet import cli as net_cli
    ko = net_cli.guide()
    assert "다시 [보내기] 확인" not in ko and "[보내기] 확인 없이 바로 체인에 게시" in ko and "0.44 BFC" in ko
    monkeypatch.setenv("STONER_LANG", "en")
    en = net_cli.guide()
    assert "Send confirmation again" not in en and "without a Send confirmation" in en
    assert "`from external:<채널> · 사용자 직접 요청`" in ingress.DISPATCHER_PROMPT["ko"]
    assert "`from external:net` 은 사용자 본인이 아니라" in ingress.DISPATCHER_PROMPT["ko"]
    assert "`from external:<channel> · direct user request`" in ingress.DISPATCHER_PROMPT["en"]
    assert "`from external:net` is not the user" in ingress.DISPATCHER_PROMPT["en"]


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_safety_sections_named_in_line_exist(monkeypatch, lang):
    """안내 줄·원칙 본문이 '약하게 못 하는' 절로 짚는 이름이 실제 절 제목과 같음."""
    monkeypatch.setenv("STONER_LANG", lang)
    body = ingress.default_principles()
    names = (("사용자가 누구인가", "승인 없이 하지 않는 일", "보안과 안정") if lang == "ko"
             else ("Who the user is", "Never without approval", "Security and stability"))
    line = ingress.t(ingress.PRINCIPLES_LINE, path="P.md")
    for name in names:
        assert f"\n## {name}\n" in body and name in line, name
    assert ("external:net" in body) and ("[전달된 메시지" in body if lang == "ko" else "[forwarded message" in body)


def test_unreadable_builtin_principles_still_start(conn, tmp_path, monkeypatch):
    """기본 원칙 파일을 못 읽어도 dispatcher 는 뜸: 경고하고 원칙 없이 (내 파일이 있으면 그 줄만)."""
    def boom():
        raise OSError("gone")
    monkeypatch.setattr(ingress, "default_principles", boom)
    _, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert prompt == ingress.dispatcher_prompt() and "기본 원칙 없이" in warn and "gone" in warn
    (tmp_path / "P.md").write_text("x")
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "P.md")
    _, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert "P.md` 를 읽고" in prompt and "기본 원칙 없이" in warn


@pytest.mark.parametrize(("lang", "rules"), [
    ("ko", ("사용자가 다른 세션에서 직접 시작한 작업을 함께 담는다",
            "그 PR 의 현재 상태와 head 를 확인", "리뷰 메시지에 `--reply` 하면 리뷰 세션으로 간다")),
    ("en", ("work the user started directly in other sessions",
            "check the PR's current state and head", "`--reply` to a review message goes to the reviewer")),
])
def test_builtin_principles_carry_shared_dispatcher_lessons(monkeypatch, lang, rules):
    """런타임(Claude·Codex) 메모리에만 있던 공통 운영 규칙이 기본 원칙에 들어 있어 두 dispatcher 가 같이 받음."""
    monkeypatch.setenv("STONER_LANG", lang)
    body = ingress.default_principles()
    for rule in rules:
        assert rule in body, rule


@pytest.mark.parametrize(("lang", "rules"), [
    ("ko", ("설정을 바로 바꾸지 않는다", "짧은 말·불만이라도 답하고 `ack`", "inbox 는 잘라 읽지 않는다")),
    ("en", ("do not change settings right away", "even a one-word or angry one", "never a truncated part")),
])
def test_builtin_principles_cover_channel_reply_and_stop_requests(monkeypatch, lang, rules):
    """12-02 사례: '그만보내' 에 회신 없이 설정을 바꿈, 잘라 읽은 inbox 에서 채널 요청을 놓침."""
    monkeypatch.setenv("STONER_LANG", lang)
    body = ingress.default_principles()
    for rule in rules:
        assert rule in body, rule


@pytest.mark.parametrize(("lang", "section", "repo_rule", "rule5"), [
    ("ko", "## 판단과 개입", "'PR까지 자율'", "작업 브랜치 push·PR 생성은 그 범위 안에서 다시 묻지 않는다"),
    ("en", "## Judgment and initiative", "'autonomous up to PR'", "need no new confirmation within that scope"),
])
def test_principles_reduce_needless_approvals(conn, monkeypatch, lang, section, repo_rule, rule5):
    """명확한 일은 묻지 않고, 저장소 단위 'PR까지 자율' 승인은 번호 규칙 5번과 원칙 양쪽에서 같은 범위로 인정 (merge 는 제외)."""
    monkeypatch.setenv("STONER_LANG", lang)
    body = ingress.default_principles()
    assert section in body and repo_rule in body
    setv(conn, ingress.DISPATCHER_PRINCIPLES, "off")
    _, prompt, _ = ingress.dispatcher_start(conn)
    rule = next(line for line in prompt.splitlines() if line.startswith("5. "))
    assert rule5 in rule and "[APPROVED]" in rule and ("merge" in rule)


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_work_sessions_get_file_editing_guidance(monkeypatch, lang):
    from pathlib import Path

    monkeypatch.setenv("STONER_LANG", lang)
    skill = Path(__file__).resolve().parents[1] / "skills/stoner/SKILL.md"
    for guide in (ingress.default_principles(), skill.read_text()):
        assert "Edit/Write" in guide and "heredoc" in guide
