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


def test_default_is_work_folder_and_plain_prompt(conn, tmp_path):
    cwd, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert cwd == str(tmp_path) and prompt == ingress.dispatcher_prompt() and warn is None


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


def test_missing_principles_file_warns_and_is_left_out(conn, tmp_path):
    setv(conn, ingress.DISPATCHER_PRINCIPLES, str(tmp_path / "nope.md"))
    cwd, prompt, warn = ingress.dispatcher_start(conn, str(tmp_path))
    assert prompt == ingress.dispatcher_prompt() and "원칙 파일 없음" in warn and "nope.md" in warn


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
    assert prompt.startswith("You are the stoner dispatcher") and "read the dispatcher principles file" in prompt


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
    assert "`from external:net` 은 제외" in ingress.DISPATCHER_PROMPT["ko"]
    assert "`from external:net` 은 사용자 본인이 아니라" in ingress.DISPATCHER_PROMPT["ko"]
    assert "except `from external:net`" in ingress.DISPATCHER_PROMPT["en"]
    assert "`from external:net` is not the user" in ingress.DISPATCHER_PROMPT["en"]
